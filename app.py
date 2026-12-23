import os
import threading

from flohmarkt.database import init_db
from flohmarkt.tasks import _background_loop
from flohmarkt.web import app
import flohmarkt.routes

init_db()

if os.environ.get("DISABLE_BACKGROUND_TASKS", "false").lower() != "true":
    threading.Thread(target=_background_loop, daemon=True).start()


if __name__ == "__main__":
    debug_mode = os.environ.get("FLASK_DEBUG", "false").lower() == "true"
    app.run(debug=debug_mode, host="0.0.0.0", port=5000)
