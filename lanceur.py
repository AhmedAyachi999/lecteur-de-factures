"""Entry point of the Windows app: if it cannot start, say why."""
import sys
import tempfile
import traceback
from pathlib import Path

CRASH = Path(tempfile.gettempdir()) / "lecteur-de-factures-erreur.txt"

if __name__ == "__main__":
    try:
        import app
        app.main("--no-browser" not in sys.argv)
    except Exception:
        CRASH.write_text(traceback.format_exc(), encoding="utf-8")
        if sys.platform == "win32" and "--no-browser" not in sys.argv:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0, f"L'application n'a pas pu démarrer.\n\nLe détail est dans :\n{CRASH}", "Lecteur de factures", 0x10)
        sys.exit(1)
