"""ملف تشغيل WSGI (PythonAnywhere / gunicorn / uWSGI).

الاستخدام على PythonAnywhere: في تبويب Web، ملف الـ WSGI، خليه:

    import sys, os
    path = "/home/<username>/mysite/smart_queue_web"
    if path not in sys.path:
        sys.path.insert(0, path)
    os.chdir(path)
    from app import app as application

أو استورد الملف ده مباشرة لو الكود كله في نفس الفولدر.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# قاعدة البيانات مسارها نسبي (smart_queue.db)، فلازم نشتغل من فولدر الكود
os.chdir(HERE)

from app import app as application  # noqa: E402

if __name__ == "__main__":
    application.run()
