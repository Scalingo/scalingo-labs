"""OCR jobs executed only by the dedicated worker process."""
import time

from rq import get_current_job

from ocr import OCREngine, render_pdf
from queueing import MODEL_ID, pdf_key

_engine = None


def load_engine():
    global _engine
    if _engine is None:
        engine = OCREngine()
        engine.load()
        _engine = engine


def process_pdf(job_id):
    if _engine is None:
        raise RuntimeError("OCR engine has not been initialized.")
    job = get_current_job()
    key = pdf_key(job_id)
    try:
        data = job.connection.get(key)
        if data is None:
            raise ValueError("PDF expired or is missing.")
        start = time.monotonic()
        result = _engine.extract(render_pdf(data))
        return {
            "model": MODEL_ID,
            **result,
            "duration_seconds": round(time.monotonic() - start, 2),
        }
    finally:
        # Keep the uploaded document out of the result and failed-job records.
        job.connection.delete(key)
