"""Which function handles which job."""

from functools import partial

from issuescout.workers.jobs import JobType
from issuescout.workers.repositories import data_delete, index_full
from issuescout.workers.runner import Handler
from issuescout.workers.services import Services


def handlers(services: Services) -> dict[JobType, Handler]:
    return {
        JobType.INDEX_FULL: partial(index_full, services),
        JobType.DATA_DELETE: partial(data_delete, services),
    }
