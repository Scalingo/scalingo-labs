"""HTTP API for the asynchronous PDF-to-text demo."""
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from redis.exceptions import RedisError
from rq.exceptions import NoSuchJobError
from rq.job import Job

from queueing import (
    MODEL_ID, QUEUE_NAME, QueueFull, enqueue_pdf, ocr_queue,
    redis_connection, worker_ready,
)

MAX_UPLOAD = 10 * 1024 * 1024
ROOT = Path(__file__).resolve().parent


def create_app(connection=None):
    connection = connection if connection is not None else redis_connection()
    queue = ocr_queue(connection)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(RedisError)
    def redis_unavailable(_request, _exc):
        return JSONResponse({"detail": "Queue unavailable."}, status_code=503)

    @app.middleware("http")
    async def limit_upload(request: Request, call_next):
        if request.method == "POST":
            try:
                content_length = int(request.headers.get("content-length", "-1"))
            except ValueError:
                return JSONResponse({"detail": "Invalid Content-Length."}, status_code=400)
            if content_length < 0:
                return JSONResponse({"detail": "Content-Length is required."}, status_code=411)
            if content_length > MAX_UPLOAD + 65536:
                return JSONResponse({"detail": "Maximum PDF size is 10 MB."}, status_code=413)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/")
    def index():
        return FileResponse(ROOT / "static" / "index.html")

    @app.get("/health")
    def health():
        ready = worker_ready(connection)
        return {"ok": True, "model": MODEL_ID,
                "status": "ready" if ready else "waiting",
                "ready": ready, "accepting_jobs": True}

    # Synchronous handlers run in FastAPI's thread pool; Redis I/O does not
    # block the event loop, and the web process never imports PyTorch.
    @app.post("/ocr", status_code=202)
    def extract(file: UploadFile = File(...)):
        try:
            data = file.file.read(MAX_UPLOAD + 1)
        finally:
            file.file.close()
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "Maximum PDF size is 10 MB.")
        if not data.startswith(b"%PDF-"):
            raise HTTPException(400, "Please upload a PDF document.")

        try:
            job_id = enqueue_pdf(queue, data)
        except QueueFull:
            raise HTTPException(429, "OCR queue is full. Try again later.")
        return {"job_id": job_id, "status": "queued",
                "status_url": f"/jobs/{job_id}"}

    @app.get("/jobs/{job_id}")
    def job_status(job_id: str):
        try:
            job = Job.fetch(job_id, connection=connection, serializer="json")
            if job.origin != QUEUE_NAME:
                raise NoSuchJobError
            status = job.get_status(refresh=True)
            response = {"job_id": job_id}
            if status == "finished":
                result = job.return_value()
                if result is None:
                    raise NoSuchJobError
                response.update(status="done", **result)
            elif status in {"queued", "deferred", "scheduled"}:
                response["status"] = "queued"
            elif status == "started":
                response["status"] = "processing"
            else:
                response.update(status="error",
                                error="OCR failed. Check the application logs.")
        except NoSuchJobError:
            raise HTTPException(404, "Unknown or expired job.")
        return response

    return app


app = create_app()
