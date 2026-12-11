"""The gateway process: ``uvicorn issuescout.api.main:app``."""

from issuescout.api.app import create_app
from issuescout.logging import configure_logging
from issuescout.settings import get_settings
from issuescout.storage.mongo import StateStore, make_database
from issuescout.workers.queue import CeleryQueue, make_celery

settings = get_settings()
configure_logging(settings.log_level)
store = StateStore(make_database(settings), settings)
store.ensure_schema()
app = create_app(settings, deliveries=store, publisher=CeleryQueue(make_celery(settings), settings))
