"""Production WSGI entrypoint for Gunicorn / Render / PythonAnywhere."""
import os
from app import app as application

app = application

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5050"))
    app.run(host="0.0.0.0", port=port, debug=False)
