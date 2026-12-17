"""Entry point: python -m app"""
import logging
import sys

import uvicorn

from . import config


def main() -> None:
    if not config.ADMIN_PASSWORD:
        print("FEHLER: ADMIN_PASSWORD ist nicht gesetzt – bitte in docker-compose.yml eintragen.",
              file=sys.stderr)
        sys.exit(1)
    logging.basicConfig(
        level=getattr(logging, config.LOG_LEVEL.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    config.ensure_data_dir()
    uvicorn.run(
        "app.main:app",
        host=config.WEB_HOST,
        port=config.WEB_PORT,
        log_level=config.LOG_LEVEL,
        proxy_headers=True,
    )


if __name__ == "__main__":
    main()
