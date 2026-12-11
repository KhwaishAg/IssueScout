"""Which function handles which job."""

from functools import partial

from issuescout.workers.history import history_add
from issuescout.workers.jobs import JobType
from issuescout.workers.repositories import data_delete, index_full, index_sync
from issuescout.workers.respond import comment_command, issue_respond
from issuescout.workers.runner import Handler
from issuescout.workers.services import Services


def handlers(services: Services) -> dict[JobType, Handler]:
    return {
        JobType.INDEX_FULL: partial(index_full, services),
        JobType.INDEX_SYNC: partial(index_sync, services),
        JobType.DATA_DELETE: partial(data_delete, services),
        JobType.HISTORY_ADD: partial(history_add, services),
        JobType.ISSUE_RESPOND: partial(issue_respond, services),
        JobType.COMMENT_ANSWER: partial(comment_command, services),
    }
