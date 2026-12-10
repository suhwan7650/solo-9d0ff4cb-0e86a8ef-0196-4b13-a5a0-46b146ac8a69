#!/usr/bin/env python3
"""Entry point for the read-line inspection service.

Docker Compose runs ``python3 app.py`` from /app.  For local development::

    python3 app.py
"""

from service.server import main

if __name__ == "__main__":
    main()
