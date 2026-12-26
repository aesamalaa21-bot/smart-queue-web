from flask import Flask, render_template, request, redirect, url_for, session, flash, abort, Response
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime, date
import uuid
import re
import json
import csv
import io
import smtplib
import threading
import os
import secrets
from email.message import EmailMessage

from database import get_db, init_db
from ai_model import predictor
from local_time import now_local, today_local

app = Flask(__name__)

# True = يلتزم بالوقت الحقيقي ومواعيد العمل (9 ص - 2 م)
ENFORCE_HOURS = True
OPEN_HOUR = 9
CLOSE_HOUR = 14

# --- قراءة المتغيرات السرية من ملف خارج الكود ---
# الملف ده مش بيتحفظ في git، وفيه QUEUE_APP_PASSWORD ولو حبيت QUEUE_SENDER_EMAIL
ENV_FILE = os.path.expanduser("~/.smartqueue_env")
if os.path.exists(ENV_FILE):
    try:
        with open(ENV_FILE, encoding="utf-8") as _f:
            for _line in _f:
                _line = _line.strip()
                if not _line or _line.startswith("#") or "=" not in _line:
                    continue
                _k, _v = _line.split("=", 1)
                os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))
    except Exception as _e:
        print(f"[ENV ERROR] {_e}")

# مفتاح الجلسة من متغير البيئة، ولو مش موجود بيتولد مفتاح عشوائي عند التشغيل
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)

# --- إعدادات كوكي الجلسة ---
# HttpOnly: الجافاسكريبت في الصفحة مش يقدر يقرا الكوكي.
# SameSite=Lax: الكوكي مش تتبعت مع طلبات POST جاية من مواقع تانية.
# Secure: الكوكي تتبعت على https بس، وده بيفترض إن الموقع شغال https
# (شوف خطوات Force HTTPS في تبويب Web على PythonAnywhere).
# لو احتجت توقفها مؤقتاً للتجربة على http: حط السطر ده في ~/.smartqueue_env
#   SESSION_COOKIE_SECURE=0
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "1") != "0",
)

# --- حماية CSRF ---
# توكن عشوائي بيتحفظ في الجلسة وبيتحط في كل فورم POST كـ hidden input،
# وأي POST من غير توكن صحيح بيترفض قبل ما يوصل للـ route.
CSRF_SESSION_KEY = "_csrf_token"


def get_csrf_token():
    token = session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token
    return token


app.jinja_env.globals["csrf_token"] = get_csrf_token


@app.before_request
def csrf_protect():
    if request.method != "POST":
        return None
    sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
    real = session.get(CSRF_SESSION_KEY) or ""
    if not real or not sent or not secrets.compare_digest(sent, real):
        flash("انتهت صلاحية الصفحة أو الطلب غير موثوق. حدّث الصفحة وجرب تاني.", "danger")
        return redirect(url_for("index"))
    return None


# --- ترجمة الحالات والأدوار للعربي (الواجهة كلها عربي) ---
TICKET_STATUS_AR = {
    "Waiting": "في الانتظار",
    "Called": "تم النداء",
    "InService": "جاري الخدمة",
    "Completed": "مكتمل",
    "Cancelled": "ملغي",
    "NoShow": "لم يحضر",
}
PAYMENT_STATUS_AR = {"Paid": "مدفوع", "Pending": "قيد الانتظار", "Failed": "فشل"}
SLOT_STATUS_AR = {"Available": "متاح", "Booked": "محجوز"}
ROLE_AR = {"student": "طالب", "employee": "موظف", "doctor": "دكتور / معيد", "admin": "أدمن"}
TICKET_STATUS_CLASS = {
    "Waiting": "bg-warning text-dark",
    "Called": "bg-success",
    "InService": "bg-info text-dark",
    "Completed": "bg-secondary",
    "Cancelled": "bg-danger",
    "NoShow": "bg-danger",
}

# --- مبالغ الرسوم (بالجنيه) ---
# المبلغ بيتحدد هنا على السيرفر حسب نوع الرسوم اللي الطالب بيختاره،
# ومش بيتاخد من الفورم خالص. أي نوع مش مكتوب هنا بيترفض.
FEE_TYPES = {
    "مصروفات دراسية": 500.0,
    "شهادة قيد": 100.0,
    "رسوم معمل": 250.0,
}


def status_ar(value):
    """حالة التذكرة/الدفع/الموعد بالعربي."""
    if not value:
        return ""
    return TICKET_STATUS_AR.get(value) or PAYMENT_STATUS_AR.get(value) or SLOT_STATUS_AR.get(value) or value


def status_class(value):
    return TICKET_STATUS_CLASS.get(value, "bg-secondary")


def role_ar(value):
    return ROLE_AR.get(value, value or "")


def money(value):
    """أرقام الفلوس: 1000.0 -> 1,000.00"""
    try:
        return f"{float(value or 0):,.2f}"
    except (TypeError, ValueError):
        return value


def hours_ar(value):
    """'09:00 - 14:00' -> 'من 9 ص إلى 2 م' (عشان الترتيب ميتقلبش في واجهة RTL)."""
    try:
        start, end = [p.strip() for p in str(value).split("-")]

        def one(t):
            hh, mm = t.split(":")[:2]
            h = int(hh)
            suffix = "ص" if h < 12 else "م"
            h12 = h % 12 or 12
            return f"{h12}" + ("" if mm == "00" else f":{mm}") + f" {suffix}"

        return f"من {one(start)} إلى {one(end)}"
    except (ValueError, AttributeError, TypeError):
        return value


app.jinja_env.filters["money"] = money
app.jinja_env.globals.update(status_ar=status_ar, status_class=status_class, role_ar=role_ar, hours_ar=hours_ar)


# --- صفحات الأخطاء بالعربي بدل صفحة Flask الإنجليزية ---
@app.errorhandler(403)
def error_403(e):
    return render_template("error.html", code=403, title="مش مسموح لك بالصفحة دي",
                           message="الصفحة دي مش من صلاحيات حسابك. ارجع للصفحة الرئيسية أو سجل دخول بحساب تاني."), 403


@app.errorhandler(404)
def error_404(e):
    return render_template("error.html", code=404, title="الصفحة غير موجودة",
                           message="اللينك اللي فتحته مش موجود أو اتغيّر. تأكد من العنوان أو ارجع للصفحة الرئيسية."), 404


@app.errorhandler(500)
def error_500(e):
    return render_template("error.html", code=500, title="حصل خطأ في السيرفر",
                           message="حصلت مشكلة مؤقتة وإحنا بنحاول نحلها. جرب تحدّث الصفحة بعد شوية."), 500

# --- إعدادات إرسال الإيميل الفعلي (Gmail SMTP) ---
SMTP_SERVER = "smtp.gmail.com"
SMTP_PORT = 465
SENDER_EMAIL = os.environ.get("QUEUE_SENDER_EMAIL", "aesamalaa21@gmail.com")
SENDER_APP_PASSWORD = os.environ.get("QUEUE_APP_PASSWORD", "")
# الإرسال بيشتغل تلقائياً لو فيه باسورد، وبيتقفل لو مفيش
EMAIL_ENABLED = bool(SENDER_APP_PASSWORD)

def _send_email_worker(to_email, subject, body):
    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = f"Smart Queue System <{SENDER_EMAIL}>"
        msg["To"] = to_email
        msg.set_content(body)

        with smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT, timeout=10) as smtp:
            smtp.login(SENDER_EMAIL, SENDER_APP_PASSWORD)
            smtp.send_message(msg)
        print(f"[EMAIL SENT] To: {to_email} | Subject: {subject}")
    except Exception as e:
        print(f"[EMAIL ERROR] To: {to_email} | Error: {e}")

def send_email_async(to_email, subject, body):
    if not EMAIL_ENABLED or not to_email:
        return
    t = threading.Thread(target=_send_email_worker, args=(to_email, subject, body), daemon=True)
    t.start()

def is_office_time_open():
    """ساعات العمل بتوقيت القاهرة (مش توقيت السيرفر UTC)."""
    if not ENFORCE_HOURS:
        return True
    now_h = now_local().hour
    return OPEN_HOUR <= now_h < CLOSE_HOUR


ARABIC_DAYS = {
    0: "الاثنين",
    1: "الثلاثاء",
    2: "الأربعاء",
    3: "الخميس",
    4: "الجمعة",
    5: "السبت",
    6: "الأحد",
}

def get_doctor_live_status(schedules):
    """Return a dict mapping doctor name -> live status info based on current day and time."""
    now = now_local()
    today_ar = ARABIC_DAYS[now.weekday()]
    now_hhmm = now.strftime("%H:%M")

    # Group schedules by doctor name
    by_doc = {}
    for s in schedules:
        by_doc.setdefault(s["name"], []).append(s)

    live_status = {}
    for name, items in by_doc.items():
        status = {"state": "free", "label": "متاح حالياً (لا توجد محاضرة الآن)", "badge": "success"}
        for s in items:
            if s["day_name"] == today_ar and s["start_time"] <= now_hhmm < s["end_time"]:
                status = {
                    "state": "busy",
                    "label": f"في محاضرة/معمل الآن ({s['course']}) — {s['location']} — ينتهي الساعة {s['end_time']}",
                    "badge": "danger"
                }
                break
        live_status[name] = status
    return live_status

# أقصى وقت انتظار منطقي (دقايق). أي سجل أكبر من كده يبقى وقته غلط (تذاكر قديمة
# اتسجلت بتوقيت UTC) ومش بنضيفه لتدريب الموديل بدل ما نزوّره.
MAX_WAIT_MINUTES = 240

CLOSED_DAYS = ("الخميس", "الجمعة")

# ترتيب أيام الأسبوع في الجدول (الأسبوع الدراسي بيبدأ السبت)
DAYS_ORDER = ["السبت", "الأحد", "الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة"]


def validate_new_slot(conn, doctor_id, slot_date, start_time, end_time):
    """فحص موعد جديد قبل إضافته. بترجّع رسالة الخطأ بالعربي، أو None لو الموعد سليم."""
    try:
        d = date.fromisoformat(slot_date)
    except (ValueError, TypeError):
        return "تاريخ الموعد غير صحيح."

    if d < today_local():
        return "مينفعش تضيف موعد في تاريخ قديم، اختار تاريخ النهاردة أو بعده."

    day_ar = ARABIC_DAYS[d.weekday()]
    if day_ar in CLOSED_DAYS:
        return f"مينفعش تضيف موعد يوم {day_ar}، الكلية مقفولة الخميس والجمعة."

    if start_time >= end_time:
        return "وقت النهاية لازم يكون بعد وقت البداية."

    now = now_local()
    if d == now.date() and end_time <= now.strftime("%H:%M"):
        return "الوقت ده عدّى خلاص، اختار ميعاد لسه جاي."

    clash = conn.execute(
        """SELECT start_time, end_time FROM appointment_slots
           WHERE doctor_id = ? AND slot_date = ?
             AND start_time < ? AND end_time > ?""",
        (doctor_id, slot_date, end_time, start_time)
    ).fetchone()
    if clash:
        return f"عندك موعد تاني في نفس الوقت ({clash['start_time']} - {clash['end_time']})، اختار وقت مختلف."

    return None


def require_role(*roles):
    """True لو الدور مسموح. مش داخل خالص -> False (يتحول للوجين).
    داخل بدور تاني -> 403 عربي بدل ما يرجع لصفحة اللوجين وهو داخل."""
    if "user_id" not in session:
        return False
    if roles and session.get("role") not in roles:
        abort(403)
    return True

def is_treasury_office(conn, office_id):
    """True لو المكتب ده مكتب الخزنة. بيعتمد على اسم المكتب مش على رقم ثابت."""
    if not office_id:
        return False
    row = conn.execute("SELECT name FROM offices WHERE id = ?", (office_id,)).fetchone()
    if not row or not row["name"]:
        return False
    name = row["name"].lower()
    return ("خزنة" in name) or ("treasury" in name)

def add_notification(conn, user_id, message, subject="إشعار من نظام الطابور الذكي - Smart Queue"):
    conn.execute(
        "INSERT INTO notifications (user_id, message, created_at) VALUES (?, ?, ?)",
        (user_id, message, now_local().strftime("%Y-%m-%d %H:%M"))
    )
    user = conn.execute("SELECT name, email FROM users WHERE id = ?", (user_id,)).fetchone()
    if user and user["email"]:
        body = (
            f"مرحباً {user['name']}،\n\n"
            f"{message}\n\n"
            f"الوقت: {now_local().strftime('%Y-%m-%d %H:%M')}\n"
            f"— نظام الطابور الذكي (Smart Queue)"
        )
        send_email_async(user["email"], subject, body)

def retrain_ai_from_db(conn):
    rows = conn.execute("SELECT * FROM queue_logs").fetchall()
    if len(rows) >= 5:
        predictor.train([dict(r) for r in rows])


def _valid_date(value):
    """تاريخ yyyy-mm-dd صحيح، أو سلسلة فاضية لو مش صحيح."""
    try:
        return date.fromisoformat(value).isoformat()
    except (ValueError, TypeError):
        return ""


def treasury_filters():
    """فلتر سجل الخزنة المشترك بين الصفحة وتصدير CSV: بحث + من تاريخ + إلى تاريخ."""
    q = request.args.get("q", "").strip()
    date_from = _valid_date(request.args.get("from", "").strip())
    date_to = _valid_date(request.args.get("to", "").strip())
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from  # لو اتقلبوا، نظبطهم

    where, params = [], []
    if q:
        like = f"%{q}%"
        where.append("(p.receipt_code LIKE ? OR u.name LIKE ? OR u.university_id LIKE ?)")
        params += [like, like, like]
    if date_from:
        where.append("substr(p.created_at, 1, 10) >= ?")
        params.append(date_from)
    if date_to:
        where.append("substr(p.created_at, 1, 10) <= ?")
        params.append(date_to)

    clause = ("WHERE " + " AND ".join(where)) if where else ""
    return q, date_from, date_to, clause, tuple(params)

@app.route("/")
def index():
    if "user_id" in session:
        role = session["role"]
        if role == "student":
            return redirect(url_for("student_dashboard"))
        elif role == "employee":
            return redirect(url_for("employee_dashboard"))
        elif role == "doctor":
            return redirect(url_for("doctor_dashboard"))
        elif role == "admin":
            return redirect(url_for("admin_dashboard"))
    return redirect(url_for("login"))

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        identifier = request.form.get("identifier", "").strip()
        password = request.form.get("password", "").strip()
        conn = get_db()
        user = conn.execute(
            "SELECT * FROM users WHERE (email = ? OR university_id = ?) AND is_active = 1",
            (identifier, identifier)
        ).fetchone()
        conn.close()
        if user and check_password_hash(user["password_hash"], password):
            session.clear()  # جلسة جديدة عند الدخول (منع تثبيت الجلسة)
            get_csrf_token()
            session["user_id"] = user["id"]
            session["name"] = user["name"]
            session["role"] = user["role"]
            session["office_id"] = user["office_id"]
            return redirect(url_for("index"))
        flash("بيانات الدخول غير صحيحة", "danger")
    return render_template("login.html")

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        uni_id = request.form.get("university_id", "").strip()
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")

        errors = []
        if not re.fullmatch(r"[A-Za-z0-9]{4,15}", uni_id):
            errors.append("الرقم الجامعي لازم يكون من 4 لـ 15 حرف/رقم إنجليزي بدون مسافات.")
        if len(name) < 3:
            errors.append("اكتب الاسم بالكامل (3 حروف على الأقل).")
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", email):
            errors.append("البريد الإلكتروني مش صح، اكتبه بالشكل example@domain.com.")
        if phone and not re.fullmatch(r"01[0125]\d{8}", phone):
            errors.append("رقم الموبايل لازم يكون 11 رقم ويبدأ بـ 010 أو 011 أو 012 أو 015.")
        if len(password) < 6:
            errors.append("كلمة المرور لازم 6 حروف/أرقام على الأقل.")

        if not errors:
            conn = get_db()
            try:
                if conn.execute("SELECT id FROM users WHERE university_id = ?", (uni_id,)).fetchone():
                    errors.append(f"الرقم الجامعي {uni_id} مسجل بالفعل. سجل دخولك أو استخدم رقم تاني.")
                if conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone():
                    errors.append(f"البريد {email} مسجل بالفعل. سجل دخولك أو استخدم بريد تاني.")
                if not errors:
                    conn.execute(
                        """INSERT INTO users (university_id, name, email, phone, password_hash, role)
                           VALUES (?, ?, ?, ?, ?, 'student')""",
                        (uni_id, name, email, phone, generate_password_hash(password))
                    )
                    conn.commit()
                    flash("تم إنشاء الحساب بنجاح! سجل دخولك الآن.", "success")
                    return redirect(url_for("login"))
            finally:
                conn.close()

        for err in errors:
            flash(err, "danger")
        return render_template("register.html", form=request.form)
    return render_template("register.html", form={})

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

# ---------------- STUDENT ----------------
@app.route("/student")
def student_dashboard():
    if not require_role("student"):
        return redirect(url_for("login"))
    conn = get_db()
    offices = conn.execute("SELECT * FROM offices").fetchall()
    office_data = []
    for o in offices:
        cnt = conn.execute(
            """SELECT COUNT(*) FROM queue_tickets t
               JOIN services s ON t.service_id = s.id
               WHERE s.office_id = ? AND t.status = 'Waiting' AND t.ticket_date = ?""",
            (o["id"], today_local().isoformat())
        ).fetchone()[0]
        office_data.append({"office": o, "waiting": cnt})

    # فلترة جداول الدكاترة والمعيدين: النهاردة (افتراضي)، يوم معين، أو الأسبوع كله
    today_ar = ARABIC_DAYS[now_local().weekday()]
    q = request.args.get("doctor_q", "").strip()
    selected_day = request.args.get("day", "").strip()
    if selected_day != "all" and selected_day not in DAYS_ORDER:
        selected_day = ""

    where, params = [], []
    if q:
        where.append("name LIKE ?")
        params.append(f"%{q}%")
    if selected_day == "all":
        pass  # كل الأسبوع
    elif selected_day:
        where.append("day_name = ?")
        params.append(selected_day)
    else:
        where.append("day_name = ?")
        params.append(today_ar)

    sql = "SELECT * FROM doctor_schedules"
    if where:
        sql += " WHERE " + " AND ".join(where)
    schedules = conn.execute(sql, params).fetchall()
    day_order = {d: i for i, d in enumerate(DAYS_ORDER)}
    schedules = sorted(schedules, key=lambda s: (day_order.get(s["day_name"], 9), s["start_time"]))

    notifs = conn.execute(
        "SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT 5",
        (session["user_id"],)
    ).fetchall()
    all_for_status = conn.execute("SELECT * FROM doctor_schedules").fetchall()
    conn.close()
    doctor_status = get_doctor_live_status(all_for_status)
    now_time = now_local().strftime("%H:%M")
    return render_template(
        "student_dashboard.html",
        office_data=office_data,
        schedules=schedules,
        doctor_status=doctor_status,
        today_ar=today_ar,
        selected_day=selected_day,
        days_order=DAYS_ORDER,
        now_time=now_time,
        q=q,
        notifs=notifs,
        is_open=is_office_time_open()
    )

@app.route("/student/book/<int:office_id>", methods=["GET", "POST"])
def book_queue(office_id):
    if not require_role("student"):
        return redirect(url_for("login"))
    conn = get_db()
    office = conn.execute("SELECT * FROM offices WHERE id = ?", (office_id,)).fetchone()
    services = conn.execute("SELECT * FROM services WHERE office_id = ? AND is_active = 1", (office_id,)).fetchall()
    today = today_local().isoformat()
    now = now_local()

    service_cards = []
    for s in services:
        waiting = conn.execute(
            "SELECT COUNT(*) FROM queue_tickets WHERE service_id = ? AND status = 'Waiting' AND ticket_date = ?",
            (s["id"], today)
        ).fetchone()[0]
        est = predictor.predict(waiting + 1, office["active_employees"], now.weekday(), now.hour, s["avg_service_time"])
        service_cards.append({"service": s, "waiting": waiting, "est": est})

    if request.method == "POST":
        if not is_office_time_open() or not office["is_open"]:
            flash("المكتب مغلق حالياً. مواعيد العمل من 9 ص إلى 2 م.", "danger")
            conn.close()
            return redirect(url_for("book_queue", office_id=office_id))

        service_id = request.form.get("service_id", type=int)
        if not service_id:
            flash("اختار الخدمة الأول.", "danger")
            conn.close()
            return redirect(url_for("book_queue", office_id=office_id))
        existing = conn.execute(
            """SELECT id FROM queue_tickets
               WHERE student_id = ? AND service_id = ? AND status IN ('Waiting', 'Called', 'InService') AND ticket_date = ?""",
            (session["user_id"], service_id, today)
        ).fetchone()
        if existing:
            flash("لديك تذكرة نشطة بالفعل لهذه الخدمة (BR-01).", "warning")
            conn.close()
            return redirect(url_for("queue_status"))

        # الترقيم لكل مكتب في اليوم، مش لكل خدمة: كذا خدمة في نفس المكتب
        # كانوا بيطلّعوا نفس الرقم (A-001) في نفس الوقت.
        count_today = conn.execute(
            """SELECT COUNT(*) FROM queue_tickets t
               JOIN services s ON t.service_id = s.id
               WHERE s.office_id = ? AND t.ticket_date = ?""",
            (office_id, today)
        ).fetchone()[0]
        ticket_number = f"A-{count_today + 1:03d}"

        waiting = conn.execute(
            "SELECT COUNT(*) FROM queue_tickets WHERE service_id = ? AND status = 'Waiting' AND ticket_date = ?",
            (service_id, today)
        ).fetchone()[0]
        svc = conn.execute("SELECT avg_service_time FROM services WHERE id = ?", (service_id,)).fetchone()
        est_wait = predictor.predict(waiting + 1, office["active_employees"], now.weekday(), now.hour, svc["avg_service_time"])

        conn.execute(
            """INSERT INTO queue_tickets (ticket_number, student_id, service_id, status, booked_at, estimated_wait, ticket_date)
               VALUES (?, ?, ?, 'Waiting', ?, ?, ?)""",
            (ticket_number, session["user_id"], service_id, now.strftime("%Y-%m-%d %H:%M:%S"), est_wait, today)
        )
        add_notification(conn, session["user_id"], f"تم حجز تذكرتك {ticket_number} بنجاح. وقت الانتظار المتوقع: {est_wait} دقيقة.")
        conn.commit()
        conn.close()
        flash(f"تم الحجز! رقم تذكرتك {ticket_number}", "success")
        return redirect(url_for("queue_status"))

    conn.close()
    return render_template("book_queue.html", office=office, service_cards=service_cards, is_open=is_office_time_open())

@app.route("/student/status")
def queue_status():
    if not require_role("student"):
        return redirect(url_for("login"))
    conn = get_db()
    today = today_local().isoformat()
    tickets = conn.execute(
        """SELECT t.*, s.name AS service_name, s.avg_service_time, o.name AS office_name, o.active_employees
           FROM queue_tickets t
           JOIN services s ON t.service_id = s.id
           JOIN offices o ON s.office_id = o.id
           WHERE t.student_id = ? AND t.ticket_date = ?
           ORDER BY t.id DESC""",
        (session["user_id"], today)
    ).fetchall()

    now = now_local()
    enriched = []
    for t in tickets:
        ahead = 0
        est = t["estimated_wait"]
        if t["status"] == "Waiting":
            ahead = conn.execute(
                """SELECT COUNT(*) FROM queue_tickets
                   WHERE service_id = ? AND status = 'Waiting' AND ticket_date = ? AND id < ?""",
                (t["service_id"], today, t["id"])
            ).fetchone()[0]
            est = predictor.predict(ahead + 1, t["active_employees"], now.weekday(), now.hour, t["avg_service_time"])
            if ahead == 1:
                alert_msg = f"تنبيه: قدامك شخص واحد فقط على دورك! التذكرة {t['ticket_number']} ({t['service_name']})."
                already_sent = conn.execute(
                    "SELECT id FROM notifications WHERE user_id = ? AND message = ?",
                    (session["user_id"], alert_msg)
                ).fetchone()
                if not already_sent:
                    add_notification(conn, session["user_id"], alert_msg)
                    conn.commit()
        enriched.append({"ticket": t, "ahead": ahead, "est": est})

    conn.close()
    return render_template("queue_status.html", tickets=enriched)

@app.route("/student/cancel/<int:ticket_id>", methods=["POST"])
def cancel_ticket(ticket_id):
    if not require_role("student"):
        return redirect(url_for("login"))
    conn = get_db()
    t = conn.execute("SELECT * FROM queue_tickets WHERE id = ? AND student_id = ?", (ticket_id, session["user_id"])).fetchone()
    if t and t["status"] == "Waiting":
        conn.execute("UPDATE queue_tickets SET status = 'Cancelled' WHERE id = ?", (ticket_id,))
        add_notification(conn, session["user_id"], f"تم إلغاء التذكرة {t['ticket_number']}.")
        conn.commit()
        flash("تم إلغاء التذكرة بنجاح.", "info")
    else:
        flash("لا يمكن إلغاء هذه التذكرة.", "danger")
    conn.close()
    return redirect(url_for("queue_status"))

@app.route("/student/payments", methods=["GET", "POST"])
def payments():
    if not require_role("student"):
        return redirect(url_for("login"))
    conn = get_db()
    if request.method == "POST":
        fee_type = (request.form.get("fee_type") or "").strip()
        # المبلغ من FEE_TYPES بس؛ أي amount جاي من الفورم بيتم تجاهله
        amount = FEE_TYPES.get(fee_type)
        if amount is None:
            flash("نوع الرسوم غير معروف. اختار نوع من القائمة.", "danger")
            conn.close()
            return redirect(url_for("payments"))
        receipt = f"RCP-{uuid.uuid4().hex[:8].upper()}"
        conn.execute(
            """INSERT INTO payments (student_id, fee_type, amount, status, receipt_code, created_at)
               VALUES (?, ?, ?, 'Paid', ?, ?)""",
            (session["user_id"], fee_type, amount, receipt, now_local().strftime("%Y-%m-%d %H:%M"))
        )
        add_notification(conn, session["user_id"], f"تم دفع {money(amount)} ج.م ({fee_type}). رقم الإيصال: {receipt}")
        conn.commit()
        flash(f"تم الدفع بنجاح! رقم الإيصال: {receipt}", "success")

    my_payments = conn.execute(
        "SELECT * FROM payments WHERE student_id = ? ORDER BY id DESC", (session["user_id"],)
    ).fetchall()
    conn.close()
    return render_template("payments.html", payments=my_payments, fee_types=list(FEE_TYPES.items()))

@app.route("/student/appointments", methods=["GET", "POST"])
def appointments():
    if not require_role("student"):
        return redirect(url_for("login"))
    conn = get_db()
    if request.method == "POST":
        slot_id = request.form.get("slot_id", type=int)
        slot = conn.execute("SELECT * FROM appointment_slots WHERE id = ?", (slot_id,)).fetchone() if slot_id else None
        slot_end = f"{slot['slot_date']} {slot['end_time']}" if slot else ""
        if slot and slot["status"] == "Available" and slot_end > now_local().strftime("%Y-%m-%d %H:%M"):
            conn.execute(
                "UPDATE appointment_slots SET student_id = ?, status = 'Booked' WHERE id = ?",
                (session["user_id"], slot_id)
            )
            add_notification(conn, session["user_id"], f"تم حجز موعد يوم {slot['slot_date']} الساعة {slot['start_time']}.")
            conn.commit()
            flash("تم حجز الموعد بنجاح!", "success")
        elif slot and slot["status"] == "Available":
            flash("عذراً، هذا الموعد انتهى بالفعل.", "danger")
        else:
            flash("عذراً، هذا الموعد تم حجزه بالفعل (BR-04).", "danger")

    # مواعيد النهاردة المتاحة بس (واللي وقتها لسه مجاش)
    now = now_local()
    today_str = now.date().isoformat()
    now_hhmm = now.strftime("%H:%M")
    available = conn.execute(
        """SELECT a.*, u.name AS doctor_name
           FROM appointment_slots a JOIN users u ON a.doctor_id = u.id
           WHERE a.status = 'Available'
             AND a.slot_date = ?
             AND a.end_time > ?
           ORDER BY a.start_time""",
        (today_str, now_hhmm)
    ).fetchall()
    mine = conn.execute(
        """SELECT a.*, u.name AS doctor_name
           FROM appointment_slots a JOIN users u ON a.doctor_id = u.id
           WHERE a.student_id = ? ORDER BY a.slot_date, a.start_time""",
        (session["user_id"],)
    ).fetchall()
    conn.close()
    return render_template("appointments.html", available=available, mine=mine)

# ---------------- EMPLOYEE ----------------
@app.route("/employee")
def employee_dashboard():
    if not require_role("employee"):
        return redirect(url_for("login"))
    conn = get_db()
    office_id = session.get("office_id") or 1
    today = today_local().isoformat()
    office = conn.execute("SELECT * FROM offices WHERE id = ?", (office_id,)).fetchone()
    current = conn.execute(
        """SELECT t.*, u.name AS student_name, s.name AS service_name
           FROM queue_tickets t
           JOIN users u ON t.student_id = u.id
           JOIN services s ON t.service_id = s.id
           WHERE s.office_id = ? AND t.status IN ('Called', 'InService') AND t.ticket_date = ?
           ORDER BY t.id ASC LIMIT 1""",
        (office_id, today)
    ).fetchone()
    waiting = conn.execute(
        """SELECT t.*, u.name AS student_name, s.name AS service_name
           FROM queue_tickets t
           JOIN users u ON t.student_id = u.id
           JOIN services s ON t.service_id = s.id
           WHERE s.office_id = ? AND t.status = 'Waiting' AND t.ticket_date = ?
           ORDER BY t.id ASC""",
        (office_id, today)
    ).fetchall()
    done_count = conn.execute(
        """SELECT COUNT(*) FROM queue_tickets t
           JOIN services s ON t.service_id = s.id
           WHERE s.office_id = ? AND t.status = 'Completed' AND t.ticket_date = ?""",
        (office_id, today)
    ).fetchone()[0]
    is_treasury = is_treasury_office(conn, office_id)
    conn.close()
    return render_template(
        "employee_dashboard.html",
        office=office, current=current, waiting=waiting, done_count=done_count,
        is_treasury=is_treasury
    )

@app.route("/employee/payments")
def treasury_payments():
    """سجل مدفوعات الخزنة: فلتر بالتاريخ والبحث + إجماليات لكل نوع رسوم. لمكتب الخزنة فقط."""
    if not require_role("employee"):
        return redirect(url_for("login"))
    conn = get_db()
    office_id = session.get("office_id")
    if not is_treasury_office(conn, office_id):
        conn.close()
        abort(403)
    office = conn.execute("SELECT * FROM offices WHERE id = ?", (office_id,)).fetchone()

    q, date_from, date_to, where, params = treasury_filters()

    rows = conn.execute(
        f"""SELECT p.*, u.name AS student_name, u.university_id AS student_university_id
            FROM payments p
            LEFT JOIN users u ON p.student_id = u.id
            {where}
            ORDER BY p.created_at DESC, p.id DESC""",
        params
    ).fetchall()

    by_fee = conn.execute(
        f"""SELECT p.fee_type, COUNT(*) AS cnt, COALESCE(SUM(p.amount), 0) AS total
            FROM payments p
            LEFT JOIN users u ON p.student_id = u.id
            {where}
            GROUP BY p.fee_type
            ORDER BY total DESC""",
        params
    ).fetchall()

    period_total = conn.execute(
        f"""SELECT COALESCE(SUM(p.amount), 0) FROM payments p
            LEFT JOIN users u ON p.student_id = u.id {where}""",
        params
    ).fetchone()[0]

    today = today_local().isoformat()
    collected_today = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status = 'Paid' AND created_at LIKE ?",
        (f"{today}%",)
    ).fetchone()[0]
    collected_total = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status = 'Paid'"
    ).fetchone()[0]
    paid_count = conn.execute(
        "SELECT COUNT(*) FROM payments WHERE status = 'Paid'"
    ).fetchone()[0]
    conn.close()
    return render_template(
        "treasury_payments.html",
        office=office, rows=rows, q=q, today=today,
        date_from=date_from, date_to=date_to, period_total=period_total,
        by_fee=by_fee,
        collected_today=collected_today, collected_total=collected_total,
        paid_count=paid_count
    )


@app.route("/employee/payments/export.csv")
def treasury_export():
    """تصدير المدفوعات المفلترة (نفس فلتر الصفحة) كـ CSV بيفتح في Excel بالعربي."""
    if not require_role("employee"):
        return redirect(url_for("login"))
    conn = get_db()
    if not is_treasury_office(conn, session.get("office_id")):
        conn.close()
        abort(403)

    q, date_from, date_to, where, params = treasury_filters()
    rows = conn.execute(
        f"""SELECT p.*, u.name AS student_name, u.university_id AS student_university_id
            FROM payments p
            LEFT JOIN users u ON p.student_id = u.id
            {where}
            ORDER BY p.created_at DESC, p.id DESC""",
        params
    ).fetchall()
    conn.close()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["رقم الإيصال", "اسم الطالب", "الرقم الجامعي", "نوع الرسوم", "المبلغ (ج.م)", "الحالة", "التاريخ والوقت"])
    total = 0.0
    for p in rows:
        total += float(p["amount"] or 0)
        writer.writerow([
            p["receipt_code"], p["student_name"] or "", p["student_university_id"] or "",
            p["fee_type"], f"{float(p['amount'] or 0):.2f}", status_ar(p["status"]), p["created_at"],
        ])
    writer.writerow(["الإجمالي", "", "", "", f"{total:.2f}", "", f"{len(rows)} عملية"])

    filename = f"treasury-payments-{today_local().isoformat()}.csv"
    # \ufeff (BOM) عشان Excel يقرا العربي صح
    body = "\ufeff" + buf.getvalue()
    return Response(
        body,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )

@app.route("/employee/action", methods=["POST"])
def employee_action():
    if not require_role("employee"):
        return redirect(url_for("login"))
    action = request.form.get("action", "")
    office_id = session.get("office_id") or 1
    today = today_local().isoformat()
    now_str = now_local().strftime("%Y-%m-%d %H:%M:%S")
    tid = request.form.get("ticket_id", type=int)
    conn = get_db()

    if action in ("delete", "start", "complete", "noshow") and not tid:
        flash("اختار التذكرة الأول.", "danger")
        conn.close()
        return redirect(url_for("employee_dashboard"))

    if action == "call_next":
        nxt = conn.execute(
            """SELECT t.*, s.id AS sid FROM queue_tickets t
               JOIN services s ON t.service_id = s.id
               WHERE s.office_id = ? AND t.status = 'Waiting' AND t.ticket_date = ?
               ORDER BY t.id ASC LIMIT 1""",
            (office_id, today)
        ).fetchone()
        if nxt:
            conn.execute("UPDATE queue_tickets SET status = 'Called', called_at = ? WHERE id = ?", (now_str, nxt["id"]))
            add_notification(conn, nxt["student_id"], f"دورك الآن! التذكرة {nxt['ticket_number']} يرجى التوجه للشباك.")
            flash(f"تم نداء التذكرة {nxt['ticket_number']}", "success")
        else:
            flash("لا يوجد طلاب في الانتظار.", "info")

    elif action == "delete":
        t = conn.execute("SELECT * FROM queue_tickets WHERE id = ?", (tid,)).fetchone()
        if t and t["status"] == "Waiting":
            conn.execute("UPDATE queue_tickets SET status = 'Cancelled' WHERE id = ?", (tid,))
            add_notification(conn, t["student_id"], f"تم إلغاء/حذف التذكرة {t['ticket_number']} بواسطة الموظف.")
            flash(f"تم حذف التذكرة {t['ticket_number']} من الطابور.", "info")
        else:
            flash("لا يمكن حذف هذه التذكرة.", "danger")

    elif action in ("start", "complete", "noshow"):
        t = conn.execute(
            """SELECT t.*, s.avg_service_time, o.active_employees
               FROM queue_tickets t
               JOIN services s ON t.service_id = s.id
               JOIN offices o ON s.office_id = o.id
               WHERE t.id = ?""",
            (tid,)
        ).fetchone()
        if t:
            if action == "start":
                conn.execute("UPDATE queue_tickets SET status = 'InService', started_at = ? WHERE id = ?", (now_str, tid))
                flash("بدأت الخدمة.", "info")
            elif action == "noshow":
                conn.execute("UPDATE queue_tickets SET status = 'NoShow', completed_at = ? WHERE id = ?", (now_str, tid))
                flash("تم تسجيل عدم حضور (No-Show).", "warning")
            elif action == "complete":
                conn.execute("UPDATE queue_tickets SET status = 'Completed', completed_at = ? WHERE id = ?", (now_str, tid))

                # وقت الانتظار الحقيقي = من الحجز لحد ما الطالب اتنادى (أو لحد الإتمام لو مفيش نداء).
                # التذاكر القديمة اللي اتسجلت بتوقيت UTC بيدي فرق مستحيل، فالسجل ده مش
                # بيتضاف لتدريب الموديل خالص بدل ما نقصّه على 6 ساعات ونفسد الداتا.
                try:
                    booked_dt = datetime.strptime(t["booked_at"], "%Y-%m-%d %H:%M:%S")
                except (ValueError, TypeError):
                    booked_dt = None

                end_at = t["called_at"] or t["started_at"]
                try:
                    end_dt = datetime.strptime(end_at, "%Y-%m-%d %H:%M:%S") if end_at else now_local()
                except (ValueError, TypeError):
                    end_dt = now_local()

                actual_wait = (end_dt - booked_dt).total_seconds() / 60.0 if booked_dt else None

                if booked_dt is not None and actual_wait is not None and 0 <= actual_wait <= MAX_WAIT_MINUTES:
                    # مدة الخدمة = من بدء الخدمة للإتمام، ولو مفيش بداية نستخدم المتوسط
                    duration = t["avg_service_time"]
                    if t["started_at"]:
                        try:
                            started_dt = datetime.strptime(t["started_at"], "%Y-%m-%d %H:%M:%S")
                            duration = max(1.0, (now_local() - started_dt).total_seconds() / 60.0)
                        except (ValueError, TypeError):
                            duration = t["avg_service_time"]
                    conn.execute(
                        """INSERT INTO queue_logs
                           (ticket_id, service_id, position, active_employees, day_of_week, hour, avg_service_time, actual_wait, service_duration, logged_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (tid, t["service_id"], 1, t["active_employees"], booked_dt.weekday(), booked_dt.hour,
                         t["avg_service_time"], round(actual_wait, 2), round(float(duration), 2), now_str)
                    )
                    retrain_ai_from_db(conn)
                    flash("تم إتمام الخدمة وتسجيلها لتدريب موديل الذكاء الاصطناعي.", "success")
                else:
                    flash("تم إتمام الخدمة، بس السجل ده مش هيتضاف لتدريب الموديل (وقت الحجز قديم أو غير منطقي).", "warning")

    conn.commit()
    conn.close()
    return redirect(url_for("employee_dashboard"))

# ---------------- DOCTOR / TA ----------------
@app.route("/doctor", methods=["GET", "POST"])
def doctor_dashboard():
    if not require_role("doctor"):
        return redirect(url_for("login"))
    conn = get_db()
    if request.method == "POST":
        slot_date = request.form.get("slot_date", "").strip()
        start_time = request.form.get("start_time", "").strip()
        end_time = request.form.get("end_time", "").strip()

        error = validate_new_slot(conn, session["user_id"], slot_date, start_time, end_time)
        if error:
            flash(error, "danger")
        else:
            conn.execute(
                "INSERT INTO appointment_slots (doctor_id, slot_date, start_time, end_time) VALUES (?, ?, ?, ?)",
                (session["user_id"], slot_date, start_time, end_time)
            )
            conn.commit()
            flash("تم إضافة الموعد بنجاح.", "success")

    slots = conn.execute(
        """SELECT a.*, u.name AS student_name
           FROM appointment_slots a LEFT JOIN users u ON a.student_id = u.id
           WHERE a.doctor_id = ? ORDER BY a.slot_date, a.start_time""",
        (session["user_id"],)
    ).fetchall()
    conn.close()

    # تجميع المواعيد بالتاريخ عشان الجدول ميبقاش 50 سطر ورا بعض
    grouped = []
    for s in slots:
        if not grouped or grouped[-1]["date"] != s["slot_date"]:
            try:
                day_ar = ARABIC_DAYS[date.fromisoformat(s["slot_date"]).weekday()]
            except (ValueError, TypeError):
                day_ar = ""
            grouped.append({"date": s["slot_date"], "day_ar": day_ar, "slots": [], "available": 0, "booked": 0})
        group = grouped[-1]
        group["slots"].append(s)
        if s["status"] == "Available":
            group["available"] += 1
        elif s["status"] == "Booked":
            group["booked"] += 1

    return render_template("doctor_dashboard.html", slots=slots, grouped=grouped, today_str=today_local().isoformat())

@app.route("/doctor/delete/<int:slot_id>", methods=["POST"])
def delete_slot(slot_id):
    if not require_role("doctor"):
        return redirect(url_for("login"))
    conn = get_db()
    slot = conn.execute("SELECT * FROM appointment_slots WHERE id = ? AND doctor_id = ?", (slot_id, session["user_id"])).fetchone()
    if slot and slot["status"] == "Available":
        conn.execute("DELETE FROM appointment_slots WHERE id = ?", (slot_id,))
        conn.commit()
        flash("تم حذف الموعد.", "info")
    else:
        flash("لا يمكن حذف موعد محجوز.", "danger")
    conn.close()
    return redirect(url_for("doctor_dashboard"))

# ---------------- ADMIN ----------------
@app.route("/admin")
def admin_dashboard():
    if not require_role("admin"):
        return redirect(url_for("login"))
    conn = get_db()
    today = today_local().isoformat()
    total = conn.execute("SELECT COUNT(*) FROM queue_tickets WHERE ticket_date = ?", (today,)).fetchone()[0]
    completed = conn.execute("SELECT COUNT(*) FROM queue_tickets WHERE status = 'Completed' AND ticket_date = ?", (today,)).fetchone()[0]
    waiting = conn.execute("SELECT COUNT(*) FROM queue_tickets WHERE status = 'Waiting' AND ticket_date = ?", (today,)).fetchone()[0]
    cancelled = conn.execute("SELECT COUNT(*) FROM queue_tickets WHERE status IN ('Cancelled', 'NoShow') AND ticket_date = ?", (today,)).fetchone()[0]
    total_paid = conn.execute("SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status = 'Paid'").fetchone()[0]
    total_appts = conn.execute("SELECT COUNT(*) FROM appointment_slots WHERE status = 'Booked'").fetchone()[0]
    offices = conn.execute("SELECT * FROM offices").fetchall()
    services = conn.execute("SELECT s.*, o.name AS office_name FROM services s JOIN offices o ON s.office_id = o.id").fetchall()
    conn.close()
    return render_template(
        "admin_dashboard.html",
        total=total, completed=completed, waiting=waiting, cancelled=cancelled,
        total_paid=total_paid, total_appts=total_appts,
        offices=offices, services=services,
        mae=predictor.mae, rmse=predictor.rmse
    )

ADMIN_ROLES = ("student", "employee", "doctor", "admin")


@app.route("/admin/add_office", methods=["POST"])
def admin_add_office():
    if not require_role("admin"):
        return redirect(url_for("login"))
    name = request.form.get("name", "").strip()
    try:
        emp = max(1, int(request.form.get("active_employees", 1)))
    except (TypeError, ValueError):
        emp = 1
    if len(name) < 3:
        flash("اكتب اسم مكتب صحيح (3 حروف على الأقل).", "danger")
        return redirect(url_for("admin_dashboard"))
    conn = get_db()
    conn.execute("INSERT INTO offices (name, active_employees) VALUES (?, ?)", (name, emp))
    conn.commit()
    conn.close()
    flash("تم إضافة المكتب بنجاح.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/offices/<int:office_id>/edit", methods=["POST"])
def admin_office_edit(office_id):
    """تعديل مكتب: الاسم، عدد الموظفين، مواعيد العمل، فاتح/مقفول."""
    if not require_role("admin"):
        return redirect(url_for("login"))
    conn = get_db()
    office = conn.execute("SELECT * FROM offices WHERE id = ?", (office_id,)).fetchone()
    if not office:
        conn.close()
        abort(404)
    name = request.form.get("name", "").strip() or office["name"]
    try:
        emp = max(1, int(request.form.get("active_employees", office["active_employees"])))
    except (TypeError, ValueError):
        emp = office["active_employees"]
    hours = request.form.get("working_hours", "").strip() or office["working_hours"]
    is_open = 1 if request.form.get("is_open") else 0
    conn.execute(
        "UPDATE offices SET name = ?, active_employees = ?, working_hours = ?, is_open = ? WHERE id = ?",
        (name, emp, hours, is_open, office_id)
    )
    conn.commit()
    conn.close()
    flash(f"تم تحديث مكتب «{name}».", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/services/add", methods=["POST"])
def admin_service_add():
    if not require_role("admin"):
        return redirect(url_for("login"))
    name = request.form.get("name", "").strip()
    try:
        office_id = int(request.form.get("office_id", 0))
        avg_time = max(1, int(request.form.get("avg_service_time", 5)))
    except (TypeError, ValueError):
        flash("اختار المكتب ومتوسط وقت الخدمة صح.", "danger")
        return redirect(url_for("admin_dashboard"))
    if len(name) < 3:
        flash("اكتب اسم خدمة صحيح (3 حروف على الأقل).", "danger")
        return redirect(url_for("admin_dashboard"))
    conn = get_db()
    if not conn.execute("SELECT id FROM offices WHERE id = ?", (office_id,)).fetchone():
        conn.close()
        flash("المكتب اللي اخترته مش موجود.", "danger")
        return redirect(url_for("admin_dashboard"))
    conn.execute(
        "INSERT INTO services (office_id, name, avg_service_time) VALUES (?, ?, ?)",
        (office_id, name, avg_time)
    )
    conn.commit()
    conn.close()
    flash("تم إضافة الخدمة بنجاح.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/services/<int:service_id>/toggle", methods=["POST"])
def admin_service_toggle(service_id):
    if not require_role("admin"):
        return redirect(url_for("login"))
    conn = get_db()
    svc = conn.execute("SELECT * FROM services WHERE id = ?", (service_id,)).fetchone()
    if not svc:
        conn.close()
        abort(404)
    new_state = 0 if svc["is_active"] else 1
    conn.execute("UPDATE services SET is_active = ? WHERE id = ?", (new_state, service_id))
    conn.commit()
    conn.close()
    flash(("تم تفعيل الخدمة." if new_state else "تم إيقاف الخدمة مؤقتاً."), "info")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/users")
def admin_users():
    """إدارة المستخدمين: عرض + فلتر بالدور والبحث."""
    if not require_role("admin"):
        return redirect(url_for("login"))
    conn = get_db()
    role = request.args.get("role", "").strip()
    q = request.args.get("q", "").strip()

    where, params = [], []
    if role in ADMIN_ROLES:
        where.append("u.role = ?")
        params.append(role)
    if q:
        like = f"%{q}%"
        where.append("(u.name LIKE ? OR u.email LIKE ? OR u.university_id LIKE ?)")
        params += [like, like, like]

    sql = """SELECT u.*, o.name AS office_name FROM users u
             LEFT JOIN offices o ON u.office_id = o.id"""
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY u.is_active DESC, u.role, u.name"
    users = conn.execute(sql, params).fetchall()

    offices = conn.execute("SELECT * FROM offices ORDER BY id").fetchall()
    counts = {r["role"]: r["c"] for r in conn.execute(
        "SELECT role, COUNT(*) AS c FROM users GROUP BY role").fetchall()}
    conn.close()
    return render_template("admin_users.html", users=users, offices=offices, role=role, q=q,
                           counts=counts, roles=ADMIN_ROLES)


def _validate_user_fields(role, name, email, uni_id, phone, password, office_id, password_required):
    errors = []
    if role not in ADMIN_ROLES:
        errors.append("اختار دور صحيح للمستخدم.")
    if len(name) < 3:
        errors.append("اكتب الاسم بالكامل (3 حروف على الأقل).")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", email):
        errors.append("البريد الإلكتروني مش صح، اكتبه بالشكل example@domain.com.")
    if uni_id and not re.fullmatch(r"[A-Za-z0-9]{3,20}", uni_id):
        errors.append("الرقم الجامعي/الكود لازم يكون من 3 لـ 20 حرف/رقم إنجليزي.")
    if phone and not re.fullmatch(r"01[0125]\d{8}", phone):
        errors.append("رقم الموبايل لازم يكون 11 رقم ويبدأ بـ 010 أو 011 أو 012 أو 015.")
    if password_required and len(password) < 6:
        errors.append("كلمة المرور لازم 6 حروف/أرقام على الأقل.")
    if password and len(password) < 6:
        errors.append("كلمة المرور الجديدة لازم 6 حروف/أرقام على الأقل.")
    if role == "employee" and not office_id:
        errors.append("اختار المكتب اللي الموظف بيشتغل فيه.")
    return errors


@app.route("/admin/users/add", methods=["POST"])
def admin_user_add():
    if not require_role("admin"):
        return redirect(url_for("login"))
    role = request.form.get("role", "student").strip()
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    uni_id = request.form.get("university_id", "").strip() or None
    phone = request.form.get("phone", "").strip()
    password = request.form.get("password", "")
    office_id = request.form.get("office_id", "").strip()
    office_id = int(office_id) if office_id.isdigit() else None
    if role != "employee":
        office_id = None

    errors = _validate_user_fields(role, name, email, uni_id, phone, password, office_id, True)
    if errors:
        for err in errors:
            flash(err, "danger")
        return redirect(url_for("admin_users"))

    conn = get_db()
    if conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone():
        errors.append(f"البريد {email} مسجل بالفعل.")
    if uni_id and conn.execute("SELECT id FROM users WHERE university_id = ?", (uni_id,)).fetchone():
        errors.append(f"الكود {uni_id} مسجل بالفعل.")
    if errors:
        conn.close()
        for err in errors:
            flash(err, "danger")
        return redirect(url_for("admin_users"))

    conn.execute(
        """INSERT INTO users (university_id, name, email, phone, password_hash, role, office_id)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (uni_id, name, email, phone, generate_password_hash(password), role, office_id)
    )
    conn.commit()
    conn.close()
    flash(f"تم إضافة المستخدم «{name}» بدور {role_ar(role)}.", "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/users/<int:user_id>", methods=["GET", "POST"])
def admin_user_edit(user_id):
    if not require_role("admin"):
        return redirect(url_for("login"))
    conn = get_db()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user:
        conn.close()
        abort(404)
    offices = conn.execute("SELECT * FROM offices ORDER BY id").fetchall()

    if request.method == "POST":
        role = request.form.get("role", user["role"]).strip()
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        uni_id = request.form.get("university_id", "").strip() or None
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        office_id = request.form.get("office_id", "").strip()
        office_id = int(office_id) if office_id.isdigit() else None
        if role != "employee":
            office_id = None
        is_priority = 1 if request.form.get("is_priority") else 0
        is_active = 1 if request.form.get("is_active") else 0

        errors = _validate_user_fields(role, name, email, uni_id, phone, password, office_id, False)
        if user["id"] == session.get("user_id") and not is_active:
            errors.append("مينفعش توقف حسابك انت.")
        if conn.execute("SELECT id FROM users WHERE email = ? AND id != ?", (email, user_id)).fetchone():
            errors.append(f"البريد {email} مستخدم في حساب تاني.")
        if uni_id and conn.execute("SELECT id FROM users WHERE university_id = ? AND id != ?", (uni_id, user_id)).fetchone():
            errors.append(f"الكود {uni_id} مستخدم في حساب تاني.")

        if errors:
            conn.close()
            for err in errors:
                flash(err, "danger")
            return redirect(url_for("admin_user_edit", user_id=user_id))

        conn.execute(
            """UPDATE users SET university_id = ?, name = ?, email = ?, phone = ?, role = ?,
                   office_id = ?, is_priority = ?, is_active = ? WHERE id = ?""",
            (uni_id, name, email, phone, role, office_id, is_priority, is_active, user_id)
        )
        if password:
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                         (generate_password_hash(password), user_id))
        conn.commit()
        conn.close()
        flash(f"تم تحديث بيانات «{name}».", "success")
        return redirect(url_for("admin_users"))

    conn.close()
    return render_template("admin_user_edit.html", user=user, offices=offices, roles=ADMIN_ROLES)


@app.route("/admin/users/<int:user_id>/toggle", methods=["POST"])
def admin_user_toggle(user_id):
    """تعطيل/تفعيل حساب."""
    if not require_role("admin"):
        return redirect(url_for("login"))
    conn = get_db()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user:
        conn.close()
        abort(404)
    if user["id"] == session.get("user_id"):
        conn.close()
        flash("مينفعش توقف حسابك انت.", "danger")
        return redirect(url_for("admin_users"))
    new_state = 0 if user["is_active"] else 1
    conn.execute("UPDATE users SET is_active = ? WHERE id = ?", (new_state, user_id))
    conn.commit()
    conn.close()
    flash((f"تم تفعيل حساب «{user['name']}»." if new_state else f"تم تعطيل حساب «{user['name']}»."), "info")
    return redirect(url_for("admin_users"))


# ---------------- شاشة العرض في المكتب ----------------
@app.route("/display/<int:office_id>")
def display_screen(office_id):
    """شاشة كبيرة تتعرض في المكتب: التذكرة الحالية + قائمة الانتظار.
    مفتوحة بدون تسجيل دخول عشان تتعرض على شاشة/تليفزيون في المكتب،
    وبتعرض رقم التذكرة والاسم الأول بس."""
    conn = get_db()
    office = conn.execute("SELECT * FROM offices WHERE id = ?", (office_id,)).fetchone()
    if not office:
        conn.close()
        abort(404)
    today = today_local().isoformat()
    current = conn.execute(
        """SELECT t.ticket_number, u.name AS student_name, s.name AS service_name, t.status
           FROM queue_tickets t
           JOIN users u ON t.student_id = u.id
           JOIN services s ON t.service_id = s.id
           WHERE s.office_id = ? AND t.status IN ('Called', 'InService') AND t.ticket_date = ?
           ORDER BY t.id ASC LIMIT 1""",
        (office_id, today)
    ).fetchone()
    waiting = conn.execute(
        """SELECT t.ticket_number, u.name AS student_name
           FROM queue_tickets t
           JOIN users u ON t.student_id = u.id
           JOIN services s ON t.service_id = s.id
           WHERE s.office_id = ? AND t.status = 'Waiting' AND t.ticket_date = ?
           ORDER BY t.id ASC LIMIT 12""",
        (office_id, today)
    ).fetchall()
    waiting_total = conn.execute(
        """SELECT COUNT(*) FROM queue_tickets t JOIN services s ON t.service_id = s.id
           WHERE s.office_id = ? AND t.status = 'Waiting' AND t.ticket_date = ?""",
        (office_id, today)
    ).fetchone()[0]
    done_count = conn.execute(
        """SELECT COUNT(*) FROM queue_tickets t JOIN services s ON t.service_id = s.id
           WHERE s.office_id = ? AND t.status = 'Completed' AND t.ticket_date = ?""",
        (office_id, today)
    ).fetchone()[0]
    conn.close()

    def first_name(name):
        return (name or "").split()[0] if name else ""

    return render_template(
        "display.html", office=office, current=current, waiting=waiting,
        waiting_total=waiting_total, done_count=done_count,
        now_time=now_local().strftime("%H:%M"),
        today=today,
        today_ar=ARABIC_DAYS[now_local().weekday()],
        first_name=first_name,
    )


# ---------------- API عامة للقراءة فقط (بوت التليجرام) ----------------
# نقطة نهاية GET /api/ticket/<query> بيستخدمها بوت التليجرام (n8n) عشان يعرف
# حالة تذكرة برقم التذكرة (زي A-003) أو بالرقم الجامعي.
# مفتوحة بدون تسجيل دخول، و GET بس (فمش محتاجة CSRF)، والرد JSON بترميز UTF-8.
# مفيش أي بيانات شخصية في الرد: مفيش اسم ولا إيميل ولا موبايل — رقم التذكرة
# والمكتب والخدمة والحالة وعدد اللي قدامه والوقت المتوقع وبس.

TICKET_STATUS_CODE = {
    "Waiting": "waiting",
    "Called": "called",
    "InService": "in_service",
    "Completed": "completed",
    "Cancelled": "cancelled",
    "NoShow": "no_show",
}
ACTIVE_TICKET_STATUSES = ("Waiting", "Called", "InService")

# الطالب ممكن يكتب الأرقام عربي (٠١٢٣) من كيبورد الموبايل، فبنحوّلها لإنجليزي
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

# نفس الأعمدة اللي محتاجينها في كل استعلام (مع بيانات الخدمة والمكتب)
_API_TICKET_COLUMNS = """
        SELECT t.id, t.ticket_number, t.ticket_date, t.status, t.booked_at,
               s.name AS service_name, s.avg_service_time,
               o.id AS office_id, o.name AS office_name, o.active_employees
        FROM queue_tickets t
        JOIN services s ON t.service_id = s.id
        JOIN offices o ON s.office_id = o.id
"""


def api_json(payload, status=200):
    """رد JSON بترميز UTF-8 صريح (العربي يطلع زي ما هو، مش escapes)."""
    body = json.dumps(payload, ensure_ascii=False)
    resp = Response(body, status=status, content_type="application/json; charset=utf-8")
    # بيانات الطابور بتتغير كل لحظة، فمينفعش تتكاش في المتصفح أو أي بروكسي
    resp.headers["Cache-Control"] = "no-store"
    return resp


def clean_api_query(raw):
    """تنضيف اللي جاي في اللينك: مسافات + أرقام عربية، وبحد أقصى للطول."""
    return (raw or "").translate(_ARABIC_DIGITS).strip()[:40]


def as_ticket_number(query):
    """'a-3' / 'A 003' / '003' -> 'A-003'. بترجّع None لو مش شكل رقم تذكرة."""
    s = query.upper().replace(" ", "").replace("_", "-")
    m = re.fullmatch(r"A-?(\d{1,6})", s) or re.fullmatch(r"(\d{1,6})", s)
    if not m:
        return None
    return "A-{:03d}".format(int(m.group(1)))


def people_ahead_in_office(conn, office_id, ticket_id, ticket_date):
    """عدد التذاكر اللي قبل التذكرة دي في نفس المكتب ونفس اليوم ولسه في الانتظار."""
    return conn.execute(
        """SELECT COUNT(*) FROM queue_tickets t
           JOIN services s ON t.service_id = s.id
           WHERE s.office_id = ? AND t.status = 'Waiting'
             AND t.ticket_date = ? AND t.id < ?""",
        (office_id, ticket_date, ticket_id)
    ).fetchone()[0]


def ticket_public_json(conn, row, now):
    """شكل التذكرة في الرد (من غير أي بيانات شخصية)."""
    status = row["status"]
    people_ahead = 0
    estimated = None
    if status == "Waiting":
        people_ahead = people_ahead_in_office(conn, row["office_id"], row["id"], row["ticket_date"])
        # نفس موديل التوقع اللي التطبيق بيستخدمه (ai_model.py)، ولو حصل أي خطأ
        # بنرجّع null بدل ما نكسر الرد.
        try:
            estimated = predictor.predict(
                people_ahead + 1,
                row["active_employees"],
                now.weekday(),
                now.hour,
                row["avg_service_time"]
            )
        except Exception:
            estimated = None
    elif status in ("Called", "InService"):
        estimated = 0  # دوره جه، مفيش انتظار

    return {
        "number": row["ticket_number"],
        "office": row["office_name"],
        "service": row["service_name"],
        "status": TICKET_STATUS_CODE.get(status, status),
        "status_ar": status_ar(status),
        "people_ahead": people_ahead,
        "estimated_wait_minutes": estimated,
        "booked_at": row["booked_at"],
    }


@app.route("/api/ticket/<query>", methods=["GET"])
def api_ticket(query):
    """حالة تذكرة برقم التذكرة أو بالرقم الجامعي (للبوت، بدون تسجيل دخول)."""
    q = clean_api_query(query)
    if not q:
        return api_json({
            "found": False,
            "message": "مفيش رقم في الطلب. ابعت رقم التذكرة (زي A-003) أو الرقم الجامعي بتاعك.",
        })

    today = today_local().isoformat()
    now = now_local()
    conn = get_db()
    try:
        # ---------- 1) بحث برقم التذكرة ----------
        # الترقيم بقى لكل مكتب، فممكن A-001 تتكرر في أكتر من مكتب في نفس اليوم.
        ticket_no = as_ticket_number(q)
        candidates = []
        if ticket_no:
            candidates = conn.execute(
                _API_TICKET_COLUMNS + """
                WHERE t.ticket_date = ? AND UPPER(REPLACE(t.ticket_number, ' ', '')) = ?
                ORDER BY t.id ASC""",
                (today, ticket_no)
            ).fetchall()

        if candidates:
            active = [c for c in candidates if c["status"] in ACTIVE_TICKET_STATUSES]
            if len(active) == 1:
                return api_json({"found": True, "ticket": ticket_public_json(conn, active[0], now)})
            if len(active) > 1 or len(candidates) > 1:
                # أكتر من تذكرة نشطة بنفس الرقم، أو مفيش نشطة وأكتر من واحدة بنفس
                # الرقم — الحالتين محتاجين الرقم الجامعي عشان نحدد التذكرة.
                return api_json({
                    "found": False,
                    "ambiguous": True,
                    "message": "في أكتر من تذكرة بالرقم ده النهاردة، لأن الترقيم لكل مكتب لوحده. "
                               "ابعت الرقم الجامعي بتاعك عشان أقولك تذكرتك بالتحديد.",
                })
            # تذكرة واحدة بس بالرقم ده (مكتملة أو ملغية) — بنرجّعها بحالتها
            return api_json({"found": True, "ticket": ticket_public_json(conn, candidates[0], now)})

        # ---------- 2) بحث بالرقم الجامعي ----------
        rows = conn.execute(
            _API_TICKET_COLUMNS + """
            JOIN users u ON t.student_id = u.id
            WHERE t.ticket_date = ? AND UPPER(u.university_id) = ?
            ORDER BY t.id ASC""",
            (today, q.upper())
        ).fetchall()

        if rows:
            if len(rows) == 1:
                # تذكرة واحدة بس النهاردة — بنرجع نفس شكل الرد القديم بالظبط
                return api_json({"found": True, "ticket": ticket_public_json(conn, rows[0], now)})

            # أكتر من تذكرة النهاردة (مثلاً تذكرة في الشؤون وتذكرة في الخزنة): بنرجعهم
            # كلهم في tickets (بترتيب الحجز)، مع رسالة عربي مختصرة، عشان البوت يعرضهم كلهم
            # بدل ما يقول إنه عنده تذكرة واحدة بس.
            return api_json({
                "found": True,
                "count": len(rows),
                "message": "عندك {} تذاكر النهاردة في أكتر من مكتب. دي كلها:".format(len(rows)),
                "tickets": [ticket_public_json(conn, r, now) for r in rows],
            })

        # ---------- 3) مفيش تذكرة النهاردة ----------
        student = None
        if re.fullmatch(r"[A-Za-z0-9]{4,15}", q):
            student = conn.execute(
                "SELECT id FROM users WHERE UPPER(university_id) = ?",
                (q.upper(),)
            ).fetchone()

        if student:
            message = "مفيش تذكرة النهاردة بالرقم الجامعي ده. لو محتاج دور، احجز تذكرة من الموقع الأول."
        else:
            message = "مفيش تذكرة بالرقم ده النهاردة. اتأكد من رقم التذكرة (زي A-003) أو ابعت الرقم الجامعي بتاعك."

        return api_json({"found": False, "message": message})
    finally:
        conn.close()


if __name__ == "__main__":
    init_db()
    app.run(debug=True)
