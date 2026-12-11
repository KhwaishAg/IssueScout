"""The worker process: ``celery -A issuescout.workers.main worker -Q ...``."""

from issuescout.logging import configure_logging
from issuescout.settings import get_settings
from issuescout.workers.handlers import handlers
from issuescout.workers.queue import CeleryQueue, make_celery, register
from issuescout.workers.runner import JobRunner
from issuescout.workers.services import build_services

settings = get_settings()
configure_logging(settings.log_level)
app = make_celery(settings)
queue = CeleryQueue(app, settings)
services = build_services(settings, queue.publish)
services.store.ensure_schema()  # unique indexes are what make retries safe
register(app, JobRunner(settings, services.store, queue, handlers(services)))
