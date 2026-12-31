"""Permanent RQ worker; preloads the OCR model once per container."""
import logging
import threading
import uuid

from redis.exceptions import RedisError
from rq import SimpleWorker

from queueing import (
    JOB_TIMEOUT, READY_PREFIX, READY_TTL, ocr_queue, redis_connection,
)
from tasks import load_engine

LOG = logging.getLogger(__name__)


def main():
    logging.basicConfig(level=logging.INFO)
    connection = redis_connection(
    socket_timeout=JOB_TIMEOUT + 300,)
    connection.ping()
    # Do this before listening to the queue. Failed initialization exits so the
    # platform can restart the worker. No PDF is taken until the model is ready.
    load_engine()
    LOG.info("OCR model ready")

    # SimpleWorker runs jobs in-process, without fork(), so PyTorch and its
    # loaded weights are reused. It does not heartbeat during long jobs;
    # publish a separate short-lived readiness key for the web API.
    worker = SimpleWorker(
        [ocr_queue(connection)], connection=connection, serializer="json",
        worker_ttl=JOB_TIMEOUT + 300,
    )
    key = READY_PREFIX + uuid.uuid4().hex
    stop = threading.Event()

    def heartbeat():
        while not stop.is_set():
            try:
                connection.set(key, "ready", ex=READY_TTL)
            except RedisError:
                LOG.exception("Unable to publish worker readiness")
            stop.wait(READY_TTL / 3)

    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        worker.work()
    finally:
        stop.set()
        thread.join(timeout=5)
        try:
            connection.delete(key)
        except RedisError:
            LOG.exception("Unable to clear worker readiness")


if __name__ == "__main__":
    main()
