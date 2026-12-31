# LightOnOCR on Scalingo

A minimal PDF-to-text demo using [LightOnOCR-3-0.8B](https://huggingface.co/lightonai/LightOnOCR-3-0.8B) on CPU, FastAPI, Redis, RQ, and a small HTML/JavaScript frontend.

## Architecture

- The `web` process accepts PDFs up to 10 MB, stores them temporarily in Redis and queues job IDs using RQ. `POST /ocr` returns HTTP 202 and a job ID; the client polls `GET /jobs/{id}`.
- The permanent `worker` process loads the model once, then consumes jobs sequentially. RQ's `SimpleWorker` executes jobs in the same process, avoiding a fork and model reload per job. It renders and extracts the first page of each PDF.
- Redis shares the queue, temporary PDF data and job results between all containers. PDFs are deleted after processing.

## Deployment

See the [TUTORIAL](https://doc.scalingo.com/tutorials/lightonocr) on Scalingo documentation for more information.
