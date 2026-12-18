"""
Postround - start the app from here:

    py -3.12 app.py

The code is in the cs2overlay folder (see README.md for what is where).
To start it with no console window, double-click start_app_hidden.vbs.
"""

import os
import sys


def _start_failed(text):
    """With no console window (start_app_hidden.vbs) a crash at start would be invisible.
    Save it to start_error.txt next to this file and show it in a Windows message box."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "start_error.txt")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        path = "(could not save start_error.txt)"
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            None, "The app could not start:\n\n" + text[-1500:] + "\n\nSaved in " + path,
            "Postround", 0x10)
    except Exception:
        pass


if __name__ == "__main__":
    if sys.stdout is None or sys.stderr is None:  # started without a console (pyw)
        # Checkup: 20 s after starting, write what the app is busy with to start_trace.txt
        # (helps find out why a start with no console window shows nothing).
        try:
            import faulthandler
            _trace = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                       "start_trace.txt"), "w", encoding="utf-8")
            faulthandler.enable(file=_trace)
            faulthandler.dump_traceback_later(20, repeat=False, file=_trace)
        except Exception:
            pass
        try:
            from cs2overlay.app import main
            main()
        except SystemExit:
            raise
        except BaseException:
            import traceback
            _start_failed(traceback.format_exc())
    else:
        from cs2overlay.app import main
        main()
