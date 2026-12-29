# LightOnOCR on Scalingo

A minimal PDF-to-text demo using [LightOnOCR-3-0.8B](https://huggingface.co/lightonai/LightOnOCR-3-0.8B) on CPU, FastAPI, and a small HTML/JavaScript frontend.

The app accepts PDF files up to 10 MB, processes the first page, and displays the extracted text. OCR is asynchronous: `POST /ocr` queues the document and returns a job ID immediately, a background worker processes jobs one at a time, and the client polls `GET /jobs/{id}` for the result. Only model initialization and job processing run in the background.

See the [TUTORIAL](https://doc.scalingo.com/tutorials/lightonocr) on Scalingo documentation for more information.
