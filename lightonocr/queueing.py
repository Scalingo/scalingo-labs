"""Shared Redis/RQ settings; importing this module never loads the model."""
import os
import uuid

from redis import Redis
from redis.exceptions import WatchError
from rq import Queue

MODEL_ID = "lightonai/LightOnOCR-3-0.8B"
QUEUE_NAME = "lightonocr"
READY_PREFIX = "lightonocr:ready:"
READY_TTL = 30
MAX_QUEUED = 8
QUEUE_TTL = 600
JOB_TIMEOUT = 600
RESULT_TTL = 1800
PDF_TTL = QUEUE_TTL + JOB_TIMEOUT + 60


class QueueFull(Exception):
    pass


def redis_connection(socket_timeout=5):
    url = os.getenv("SCALINGO_REDIS_URL") or os.getenv("REDIS_URL")
    if not url:
        raise RuntimeError("Set SCALINGO_REDIS_URL or REDIS_URL.")

    return Redis.from_url(
        url,
        socket_connect_timeout=5,
        socket_timeout=socket_timeout,
    )


def ocr_queue(connection):
    # JSON avoids RQ's default pickle deserialization.
    return Queue(QUEUE_NAME, connection=connection, serializer="json")


def pdf_key(job_id):
    return f"lightonocr:pdf:{job_id}"


def worker_ready(connection):
    return next(connection.scan_iter(match=READY_PREFIX + "*"), None) is not None


def enqueue_pdf(queue, data):
    job_id = uuid.uuid4().hex
    # Watch the queue list so concurrent web containers cannot exceed its limit.
    with queue.connection.pipeline() as pipe:
        while True:
            try:
                pipe.watch(queue.key)
                if pipe.llen(queue.key) >= MAX_QUEUED:
                    raise QueueFull
                pipe.multi()
                pipe.set(pdf_key(job_id), data, ex=PDF_TTL)
                job = queue.enqueue_call(
                    "tasks.process_pdf",
                    args=(job_id,),
                    job_id=job_id,
                    timeout=JOB_TIMEOUT,
                    ttl=QUEUE_TTL,
                    result_ttl=RESULT_TTL,
                    failure_ttl=RESULT_TTL,
                    pipeline=pipe,
                )
                pipe.execute()
                return job.id
            except WatchError:
                continue
