"""Celery on RabbitMQ: the queues of SRS 8.4 and a publisher that does not lose messages.

AMQP has no priority between queues, so priority comes from how workers are started: one
worker takes only the two urgent queues, so a long indexing job never delays a reply.

    celery -A issuescout.workers.main worker -Q issue.respond,comment.answer
    celery -A issuescout.workers.main worker -Q index.sync,index.full,maintenance
"""

from typing import Any

from celery import Celery
from kombu import Exchange, Queue

from issuescout.settings import Settings
from issuescout.workers.jobs import Job, JobType
from issuescout.workers.runner import JobRunner

TASK = "issuescout.run_job"
DEAD_LETTER = "dead-letter"
URGENT = ("issue.respond", "comment.answer")
BACKGROUND = ("index.sync", "index.full", "maintenance")

QUEUE_FOR = {
    JobType.ISSUE_RESPOND: "issue.respond",
    JobType.COMMENT_ANSWER: "comment.answer",
    JobType.INDEX_SYNC: "index.sync",
    JobType.INDEX_FULL: "index.full",
    JobType.HISTORY_ADD: "maintenance",
    JobType.LIVE_HIT: "maintenance",
    JobType.DATA_DELETE: "maintenance",
}


def queue_name(settings: Settings, name: str) -> str:
    return f"{settings.queue_prefix}{name}"


def _queue(settings: Settings, name: str) -> Queue:
    full = queue_name(settings, name)
    return Queue(full, Exchange(full, type="direct"), routing_key=full, durable=True)


def make_celery(settings: Settings) -> Celery:
    app = Celery("issuescout", broker=settings.rabbitmq_url)
    app.conf.update(
        task_queues=[_queue(settings, n) for n in (*URGENT, *BACKGROUND)],
        task_serializer="json",
        accept_content=["json"],
        task_ignore_result=True,
        task_default_delivery_mode="persistent",  # survive a broker restart
        broker_transport_options={"confirm_publish": True},  # wait until it is stored
        task_acks_late=True,  # a message is removed only after the job finished
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,  # do not hoard jobs another worker could start
        worker_enable_remote_control=False,
        broker_connection_retry_on_startup=True,
    )
    return app


class CeleryQueue:
    """Publishes jobs. Used by the gateway and by workers that retry."""

    def __init__(self, app: Celery, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    def publish(self, job: Job, delay_seconds: float = 0) -> None:
        if job.type == JobType.INDEX_SYNC and not delay_seconds:
            # Wait a little, so pushes that follow closely are synced together.
            delay_seconds = self.settings.sync_delay_seconds
        name = queue_name(self.settings, QUEUE_FOR[job.type])
        options: dict[str, Any] = {"queue": name}
        if delay_seconds:
            options["countdown"] = delay_seconds
        self.app.send_task(TASK, args=[job.to_dict()], **options)

    def dead_letter(self, job: Job, error: str) -> None:
        """Park a job that keeps failing where the operator can inspect it."""
        queue = _queue(self.settings, DEAD_LETTER)
        with self.app.producer_or_acquire() as producer:
            producer.publish(
                {"job": job.to_dict(), "error": error},
                exchange=queue.exchange,
                routing_key=queue.routing_key,
                declare=[queue],
                serializer="json",
                delivery_mode="persistent",
            )


def register(app: Celery, runner: JobRunner) -> None:
    """Make ``runner`` the consumer of every queued job."""

    # shared=False: the task belongs to this app only, with this runner.
    @app.task(name=TASK, shared=False)  # type: ignore[untyped-decorator]
    def run_job(data: dict[str, Any]) -> None:
        runner.run(Job.from_dict(data))
