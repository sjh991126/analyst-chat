"""Shade Tracker HK -- desktop launcher.

Run this instead of server.py when you want the app on your own machine:

    python desktop.py            (or double-click ShadeTracker.bat on Windows)

It starts the server on 127.0.0.1, picks a free port if the usual one is
taken, opens your default browser at the app, and keeps running until you
close the window with Ctrl+C. Nothing to install -- standard library only.

Differences from server.py, all deliberate for desktop use:
  * binds 127.0.0.1 rather than 0.0.0.0 -- the app is for this machine,
    not for the network;
  * chooses its own port instead of failing when 8778 is busy;
  * opens the browser for you.

This file is also the entry point for the packaged executable -- see
tools/build_exe.py. When frozen by PyInstaller, the data/ and static/
folders are bundled alongside the modules, and the path logic in server.py
and hkdata.py (everything relative to __file__) keeps working unchanged.
"""
import os
import socket
import sys
import threading
import webbrowser
from http.server import ThreadingHTTPServer

# When run as `python shade_tracker/desktop.py` the script directory is
# already first on sys.path, so the sibling modules import directly. The
# insert is for the frozen build, where imports resolve from the bundle.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import server as app     # noqa: E402  (imports the loaded dataset too)

PREFERRED_PORT = int(os.environ.get("SHADE_PORT", "8778"))


def _bind(host="127.0.0.1"):
    """The HTTP server, on the preferred port or a free one."""
    try:
        return ThreadingHTTPServer((host, PREFERRED_PORT), app.Handler)
    except OSError:
        # Port taken (another instance, or something else) -- let the OS
        # hand us any free port rather than refusing to start.
        return ThreadingHTTPServer((host, 0), app.Handler)


def main():
    httpd = _bind()
    port = httpd.server_address[1]
    url = "http://127.0.0.1:%d/" % port

    stats = app.DATASET.stats()
    print("Shade Tracker HK — desktop")
    print("  %d buildings, %d covers, %.1f km network (%.1f km covered)"
          % (stats["buildings"], stats["covers"],
             stats["network_metres"] / 1000.0,
             stats["covered_metres"] / 1000.0))
    print("  live HKO weather: %s" % ("on" if app.LIVE_WEATHER else "off"))
    print()
    print("  Open:  %s" % url)
    print("  Stop:  Ctrl+C (or close this window)")

    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    if os.environ.get("SHADE_NO_BROWSER") not in ("1", "true"):
        try:
            webbrowser.open(url)
        except Exception:
            # No usable browser (headless machine, odd desktop setup) --
            # the URL above is the fallback, not a reason to die.
            pass

    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        print("\nShutting down.")
        httpd.shutdown()


if __name__ == "__main__":
    main()
