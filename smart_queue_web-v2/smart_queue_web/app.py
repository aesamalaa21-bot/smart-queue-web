from flask import Flask, render_template, request, redirect, url_for, session, flash, abort
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime, date
import uuid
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

CLOSED_DAYS = ("الخميس", "الجمعة")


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
    if "user_id" not in session:
        return False
    if roles and session.get("role") not in roles:
        return False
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
        email = request.form.get("email", "").strip()
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "").strip()
        conn = get_db()
        try:
            conn.execute(
                """INSERT INTO users (university_id, name, email, phone, password_hash, role)
                   VALUES (?, ?, ?, ?, ?, 'student')""",
                (uni_id, name, email, phone, generate_password_hash(password))
            )
            conn.commit()
            flash("تم إنشاء الحساب بنجاح! سجل دخولك الآن.", "success")
            return redirect(url_for("login"))
        except Exception:
            flash("الرقم الجامعي أو البريد الإلكتروني مسجل مسبقاً.", "danger")
        finally:
            conn.close()
    return render_template("register.html")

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

    # فلترة جداول الدكاترة والمعيدين على اليوم الحالي فقط
    today_ar = ARABIC_DAYS[now_local().weekday()]
    q = request.args.get("doctor_q", "").strip()
    if q:
        schedules = conn.execute(
            "SELECT * FROM doctor_schedules WHERE name LIKE ? AND day_name = ?",
            (f"%{q}%", today_ar)
        ).fetchall()
    else:
        schedules = conn.execute(
            "SELECT * FROM doctor_schedules WHERE day_name = ?",
            (today_ar,)
        ).fetchall()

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

        service_id = int(request.form["service_id"])
        existing = conn.execute(
            """SELECT id FROM queue_tickets
               WHERE student_id = ? AND service_id = ? AND status IN ('Waiting', 'Called', 'InService') AND ticket_date = ?""",
            (session["user_id"], service_id, today)
        ).fetchone()
        if existing:
            flash("لديك تذكرة نشطة بالفعل لهذه الخدمة (BR-01).", "warning")
            conn.close()
            return redirect(url_for("queue_status"))

        count_today = conn.execute(
            "SELECT COUNT(*) FROM queue_tickets WHERE service_id = ? AND ticket_date = ?",
            (service_id, today)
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
        fee_type = request.form["fee_type"]
        amount = float(request.form["amount"])
        receipt = f"RCP-{uuid.uuid4().hex[:8].upper()}"
        conn.execute(
            """INSERT INTO payments (student_id, fee_type, amount, status, receipt_code, created_at)
               VALUES (?, ?, ?, 'Paid', ?, ?)""",
            (session["user_id"], fee_type, amount, receipt, now_local().strftime("%Y-%m-%d %H:%M"))
        )
        add_notification(conn, session["user_id"], f"تم دفع {amount} ج.م ({fee_type}). رقم الإيصال: {receipt}")
        conn.commit()
        flash(f"تم الدفع بنجاح! رقم الإيصال: {receipt}", "success")

    my_payments = conn.execute(
        "SELECT * FROM payments WHERE student_id = ? ORDER BY id DESC", (session["user_id"],)
    ).fetchall()
    conn.close()
    return render_template("payments.html", payments=my_payments)

@app.route("/student/appointments", methods=["GET", "POST"])
def appointments():
    if not require_role("student"):
        return redirect(url_for("login"))
    conn = get_db()
    if request.method == "POST":
        slot_id = int(request.form["slot_id"])
        slot = conn.execute("SELECT * FROM appointment_slots WHERE id = ?", (slot_id,)).fetchone()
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
    """سجل مدفوعات الخزنة: كل المدفوعات + بحث + إجماليات. لمكتب الخزنة فقط."""
    if not require_role("employee"):
        return redirect(url_for("login"))
    conn = get_db()
    office_id = session.get("office_id")
    if not is_treasury_office(conn, office_id):
        conn.close()
        abort(403)
    office = conn.execute("SELECT * FROM offices WHERE id = ?", (office_id,)).fetchone()

    q = request.args.get("q", "").strip()
    where, params = "", ()
    if q:
        like = f"%{q}%"
        where = """WHERE p.receipt_code LIKE ?
                     OR u.name LIKE ?
                     OR u.university_id LIKE ?"""
        params = (like, like, like)

    rows = conn.execute(
        f"""SELECT p.*, u.name AS student_name, u.university_id AS student_university_id
            FROM payments p
            LEFT JOIN users u ON p.student_id = u.id
            {where}
            ORDER BY p.created_at DESC, p.id DESC""",
        params
    ).fetchall()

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
        collected_today=collected_today, collected_total=collected_total,
        paid_count=paid_count
    )

@app.route("/employee/action", methods=["POST"])
def employee_action():
    if not require_role("employee"):
        return redirect(url_for("login"))
    action = request.form["action"]
    office_id = session.get("office_id") or 1
    today = today_local().isoformat()
    now_str = now_local().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db()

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
        tid = int(request.form["ticket_id"])
        t = conn.execute("SELECT * FROM queue_tickets WHERE id = ?", (tid,)).fetchone()
        if t and t["status"] == "Waiting":
            conn.execute("UPDATE queue_tickets SET status = 'Cancelled' WHERE id = ?", (tid,))
            add_notification(conn, t["student_id"], f"تم إلغاء/حذف التذكرة {t['ticket_number']} بواسطة الموظف.")
            flash(f"تم حذف التذكرة {t['ticket_number']} من الطابور.", "info")
        else:
            flash("لا يمكن حذف هذه التذكرة.", "danger")

    elif action in ("start", "complete", "noshow"):
        tid = int(request.form["ticket_id"])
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
                booked_dt = datetime.strptime(t["booked_at"], "%Y-%m-%d %H:%M:%S")
                actual_wait = max(1.0, (now_local() - booked_dt).total_seconds() / 60.0)
                # التذاكر المسجلة قبل تعديل التوقيت مكتوبة UTC، فالفرق بيطلع أكبر من الواقع
                # بنقصّه على 6 ساعات عشان مسمّمش بيانات تدريب الموديل
                actual_wait = min(actual_wait, 6 * 60.0)
                conn.execute(
                    """INSERT INTO queue_logs
                       (ticket_id, service_id, position, active_employees, day_of_week, hour, avg_service_time, actual_wait, service_duration, logged_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (tid, t["service_id"], 1, t["active_employees"], booked_dt.weekday(), booked_dt.hour,
                     t["avg_service_time"], actual_wait, t["avg_service_time"], now_str)
                )
                retrain_ai_from_db(conn)
                flash("تم إتمام الخدمة وتسجيلها لتدريب موديل الذكاء الاصطناعي.", "success")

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
    return render_template("doctor_dashboard.html", slots=slots, today_str=today_local().isoformat())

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

@app.route("/admin/add_office", methods=["POST"])
def admin_add_office():
    if not require_role("admin"):
        return redirect(url_for("login"))
    name = request.form["name"].strip()
    emp = int(request.form.get("active_employees", 1))
    conn = get_db()
    conn.execute("INSERT INTO offices (name, active_employees) VALUES (?, ?)", (name, emp))
    conn.commit()
    conn.close()
    flash("تم إضافة المكتب بنجاح.", "success")
    return redirect(url_for("admin_dashboard"))

if __name__ == "__main__":
    init_db()
    app.run(debug=True)
