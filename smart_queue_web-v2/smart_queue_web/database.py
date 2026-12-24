import sqlite3
from werkzeug.security import generate_password_hash
from datetime import date, timedelta

DB_NAME = "smart_queue.db"

def get_db():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    cur = conn.cursor()

    cur.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        university_id TEXT UNIQUE,
        name TEXT NOT NULL,
        email TEXT UNIQUE NOT NULL,
        phone TEXT,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL, -- student, employee, doctor, admin
        office_id INTEGER,
        is_priority INTEGER DEFAULT 0,
        is_active INTEGER DEFAULT 1
    );

    CREATE TABLE IF NOT EXISTS offices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        working_hours TEXT DEFAULT '09:00 - 14:00',
        active_employees INTEGER DEFAULT 2,
        is_open INTEGER DEFAULT 1
    );

    CREATE TABLE IF NOT EXISTS services (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        office_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        avg_service_time INTEGER DEFAULT 5,
        is_active INTEGER DEFAULT 1,
        FOREIGN KEY (office_id) REFERENCES offices(id)
    );

    CREATE TABLE IF NOT EXISTS queue_tickets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ticket_number TEXT NOT NULL,
        student_id INTEGER NOT NULL,
        service_id INTEGER NOT NULL,
        status TEXT NOT NULL, -- Waiting, Called, InService, Completed, Cancelled, NoShow
        booked_at TEXT NOT NULL,
        called_at TEXT,
        started_at TEXT,
        completed_at TEXT,
        estimated_wait INTEGER DEFAULT 0,
        ticket_date TEXT NOT NULL,
        FOREIGN KEY (student_id) REFERENCES users(id),
        FOREIGN KEY (service_id) REFERENCES services(id)
    );

    CREATE TABLE IF NOT EXISTS queue_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ticket_id INTEGER,
        service_id INTEGER NOT NULL,
        position INTEGER NOT NULL,
        active_employees INTEGER NOT NULL,
        day_of_week INTEGER NOT NULL,
        hour INTEGER NOT NULL,
        avg_service_time REAL NOT NULL,
        actual_wait REAL NOT NULL,
        service_duration REAL NOT NULL,
        logged_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        message TEXT NOT NULL,
        is_read INTEGER DEFAULT 0,
        created_at TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id)
    );

    CREATE TABLE IF NOT EXISTS payments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        student_id INTEGER NOT NULL,
        fee_type TEXT NOT NULL,
        amount REAL NOT NULL,
        status TEXT NOT NULL, -- Pending, Paid, Failed
        receipt_code TEXT,
        created_at TEXT NOT NULL,
        FOREIGN KEY (student_id) REFERENCES users(id)
    );

    CREATE TABLE IF NOT EXISTS doctor_schedules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        title TEXT NOT NULL, -- دكتور / معيد
        day_name TEXT NOT NULL, -- السبت، الأحد، ...
        start_time TEXT NOT NULL,
        end_time TEXT NOT NULL,
        course TEXT NOT NULL,
        location TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS appointment_slots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        doctor_id INTEGER NOT NULL,
        slot_date TEXT NOT NULL,
        start_time TEXT NOT NULL,
        end_time TEXT NOT NULL,
        student_id INTEGER,
        status TEXT DEFAULT 'Available', -- Available, Booked
        FOREIGN KEY (doctor_id) REFERENCES users(id),
        FOREIGN KEY (student_id) REFERENCES users(id)
    );
    """)

    # Seed initial data if empty
    if cur.execute("SELECT COUNT(*) FROM offices").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO offices (name, working_hours, active_employees, is_open) VALUES (?, ?, ?, ?)",
            [
                ("شؤون الطلاب (Student Affairs)", "09:00 - 14:00", 2, 1),
                ("الخزنة (Treasury)", "09:00 - 14:00", 2, 1),
                ("المعامل (Labs)", "09:00 - 14:00", 1, 1),
                ("مكتب العميد (Dean's Office)", "09:00 - 14:00", 1, 1),
            ]
        )

        cur.executemany(
            "INSERT INTO services (office_id, name, avg_service_time) VALUES (?, ?, ?)",
            [
                (1, "شهادة قيد (Enrollment Certificate)", 5),
                (1, "طلب مستندات (Document Request)", 8),
                (2, "دفع مصروفات (Fee Payment)", 6),
                (2, "استرداد رسوم (Refund)", 10),
                (3, "حجز معمل (Lab Booking)", 7),
                (4, "طلب مقابلة العميد (Dean Request)", 10),
            ]
        )

    if cur.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        pw = generate_password_hash("123456")
        cur.executemany(
            """INSERT INTO users (university_id, name, email, phone, password_hash, role, office_id, is_priority)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                ("2026001", "أحمد محمد علي", "student@ai.menofia.edu.eg", "01000000001", pw, "student", None, 0),
                ("2026002", "سارة محمود حسن", "sara@ai.menofia.edu.eg", "01000000002", pw, "student", None, 1),
                ("EMP001", "أ. هالة سمير", "emp@ai.menofia.edu.eg", "01000000003", pw, "employee", 1, 0),
                ("EMP002", "أ. كريم عادل", "treasury@ai.menofia.edu.eg", "01000000004", pw, "employee", 2, 0),
                ("DOC001", "د. محمود إمام", "mahmoud@ai.menofia.edu.eg", "01000000005", pw, "doctor", None, 0),
                ("DOC002", "د. أسماء عواض", "asmaa@ai.menofia.edu.eg", "01000000006", pw, "doctor", None, 0),
                ("ADM001", "المدير العام (Admin)", "admin@ai.menofia.edu.eg", "01000000007", pw, "admin", None, 0),
            ]
        )

    if cur.execute("SELECT COUNT(*) FROM doctor_schedules").fetchone()[0] == 0:
        schedules = [
            ("أ.د/ أسامة عبد الرؤوف", "دكتور", "السبت", "10:50", "12:40", "تراكيب محددة محاضرة", "مدرج الكلية"),
            ("أ.د/ أسامة عبد الرؤوف", "دكتور", "الأحد", "10:50", "12:40", "إدارة المشروعات محاضرة", "مدرج الكلية"),
            ("أ.د/ أحمد كفافي", "دكتور", "السبت", "09:00", "10:50", "التفاضل والتكامل محاضرة", "مدرج الكلية"),
            ("أ.د/ أحمد كفافي", "دكتور", "الأحد", "09:00", "10:50", "الخوارزميات وهياكل البيانات محاضرة", "مدرج الكلية"),
            ("د. محمود إمام", "دكتور", "السبت", "12:40", "14:30", "برمجة علوم البيانات محاضرة", "مدرج الأرضي"),
            ("د. محمود إمام", "دكتور", "الثلاثاء", "09:00", "10:50", "التفكير الإبداعي محاضرة", "مدرج الكلية"),
            ("د. أسماء عواض", "دكتور", "الأحد", "09:00", "10:50", "الأسس الرياضية للحوسبة محاضرة", "صالة 1"),
            ("د. أسماء عواض", "دكتور", "الأحد", "10:50", "12:40", "الأسس الرياضية للحوسبة محاضرة", "مدرج الكلية"),
            ("د. عبله سعد", "دكتور", "الاثنين", "10:50", "12:40", "الذكاء الاصطناعي محاضرة", "مدرج الكلية"),
            ("د. عبله سعد", "دكتور", "الاثنين", "09:00", "10:50", "البرمجة المنطقية محاضرة", "مدرج الأرضي"),
            ("أ.د/ مينا إبراهيم", "دكتور", "الاثنين", "09:00", "10:50", "مقدمة في صوتيات الحاسب محاضرة", "مدرج الكلية"),
            ("أ.د/ مينا إبراهيم", "دكتور", "الاثنين", "12:40", "14:30", "مقدمة في صوتيات الحاسب محاضرة", "مدرج الكلية"),
            ("د. هاجر جمال", "دكتور", "الأربعاء", "09:00", "10:50", "هندسة البرمجيات محاضرة", "مدرج الكلية"),
            ("د. هيام موسى", "دكتور", "الأربعاء", "09:00", "10:50", "أساسيات الأمن السيبراني محاضرة", "صالة 1"),
            ("أ.د/ منى مجدي", "دكتور", "الأربعاء", "10:50", "12:40", "مبادئ إلكترونيات محاضرة", "مدرج الكلية"),
            ("أ.د/ طارق خضر", "دكتور", "الأربعاء", "10:50", "12:40", "مقدمة في الروبوتات محاضرة", "مدرج الأرضي"),
            ("م. أماني عبد المنعم", "معيد", "السبت", "09:00", "10:50", "الذكاء الاصطناعي معمل", "معمل 604"),
            ("م. إسراء إبراهيم", "معيد", "السبت", "09:00", "10:50", "الخوارزميات وهياكل البيانات معمل", "معمل 603"),
            ("م. بتيلة أمين", "معيد", "السبت", "09:00", "10:50", "الذكاء الاصطناعي معمل", "معمل 605"),
            ("م. جنه حمادة", "معيد", "الاثنين", "09:00", "10:50", "الأسس الرياضية للحوسبة تمارين", "صالة 4"),
            ("م. منار ممدوح", "معيد", "الثلاثاء", "09:00", "10:50", "برمجة علوم البيانات معمل", "صالة 3"),
            ("م. أمل وهدان", "معيد", "السبت", "10:50", "12:40", "هياكل البيانات معمل", "معمل 605"),
            ("م. سهيلة لاشين", "معيد", "الاثنين", "10:50", "12:40", "مقدمة في صوتيات الحاسب تمارين", "صالة 4"),
            ("م. غادة الكيلاني", "معيد", "الاثنين", "10:50", "12:40", "برمجة علوم البيانات معمل", "معمل 606"),
            ("م. محمد غنام", "معيد", "الثلاثاء", "12:40", "14:30", "الذكاء الاصطناعي معمل", "معمل 605"),
            ("م. هبه طولان", "معيد", "الاثنين", "10:50", "12:40", "مقدمة في الروبوتات معمل", "معمل 503"),
        ]
        cur.executemany(
            """INSERT INTO doctor_schedules (name, title, day_name, start_time, end_time, course, location)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            schedules
        )

    if cur.execute("SELECT COUNT(*) FROM appointment_slots").fetchone()[0] == 0:
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        cur.executemany(
            "INSERT INTO appointment_slots (doctor_id, slot_date, start_time, end_time) VALUES (?, ?, ?, ?)",
            [
                (5, tomorrow, "11:00", "11:30"),
                (5, tomorrow, "11:30", "12:00"),
                (6, tomorrow, "12:00", "12:30"),
            ]
        )

    conn.commit()
    conn.close()
