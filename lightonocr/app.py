"""Asynchronous PDF-to-text demo: uploads are queued and processed in the background."""
import asyncio
import logging
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from ocr import MODEL_ID, OCREngine, render_pdf

LOG = logging.getLogger("uvicorn.error")
MAX_UPLOAD = 10 * 1024 * 1024
JOB_TTL = timedelta(minutes=30)
ROOT = Path(__file__).resolve().parent


def create_app(engine=None):
    engine = engine if engine is not None else OCREngine()
    state = {"status": "loading"}
    jobs = {}  # job_id -> {"status", "created", "data", "result", "error", "duration"}
    queue = asyncio.Queue()

    def load_model():
        try:
            engine.load()
            state["status"] = "ready"
            LOG.info("OCR model ready: %s", MODEL_ID)
        except Exception:
            state["status"] = "error"
            LOG.exception("Model initialization failed")

    def process_job(job_id, data):
        image = render_pdf(data)
        return engine.extract(image)

    async def worker():
        # A single worker processes jobs one at a time, so CPU inference
        # never runs concurrently.
        while True:
            job_id, data = await queue.get()
            job = jobs.get(job_id)
            if job is None:
                queue.task_done()
                continue
            job["status"] = "processing"
            start = time.monotonic()
            try:
                # OCR is blocking CPU work; run it in a thread so the event
                # loop stays responsive.
                result = await asyncio.to_thread(process_job, job_id, data)
            except Exception:
                LOG.exception("OCR inference failed for job %s", job_id)
                job["status"] = "error"
                job["error"] = "OCR failed. Check the application logs."
            else:
                job["status"] = "done"
                job["result"] = {"model": MODEL_ID, **result}
                job["duration_seconds"] = round(time.monotonic() - start, 2)
            finally:
                job["finished"] = datetime.now(timezone.utc)
                queue.task_done()

    def purge_old_jobs():
        cutoff = datetime.now(timezone.utc) - JOB_TTL
        for job_id in [j for j, job in jobs.items() if job["created"] < cutoff]:
            del jobs[job_id]

    @asynccontextmanager
    async def lifespan(_app):
        # The server binds to PORT while the model downloads; jobs are
        # processed by a single background worker once the model is ready.
        threading.Thread(target=load_model, daemon=True).start()
        worker_task = asyncio.create_task(worker())
        try:
            yield
        finally:
            worker_task.cancel()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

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
        status = state["status"]
        return {"ok": status != "error", "model": MODEL_ID,
                "status": status, "ready": status == "ready"}

    @app.post("/ocr", status_code=202)
    async def extract(file: UploadFile = File(...)):
        if state["status"] != "ready":
            await file.close()
            raise HTTPException(503, "The model is not ready.")

        data = await file.read(MAX_UPLOAD + 1)
        await file.close()
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "Maximum PDF size is 10 MB.")
        if not data.startswith(b"%PDF-"):
            raise HTTPException(400, "Please upload a PDF document.")

        purge_old_jobs()
        job_id = uuid.uuid4().hex
        jobs[job_id] = {
            "status": "queued",
            "created": datetime.now(timezone.utc),
            "data": data,
        }
        await queue.put((job_id, data))
        # Return immediately; the client polls /jobs/{id} for the result.
        return {"job_id": job_id, "status": "queued",
                "status_url": f"/jobs/{job_id}"}

    @app.get("/jobs/{job_id}")
    def job_status(job_id: str):
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "Unknown job.")
        response = {"job_id": job_id, "status": job["status"]}
        if job["status"] == "done":
            response.update(job["result"])
            response["duration_seconds"] = job["duration_seconds"]
        elif job["status"] == "error":
            response["error"] = job["error"]
        return response

    return app


app = create_app()
