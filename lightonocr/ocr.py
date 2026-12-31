"""PDF rendering and CPU-only LightOnOCR inference."""

import logging
import os
import time

from PIL import Image

from queueing import MODEL_ID

LOG = logging.getLogger(__name__)

MODEL_REVISION = "36d8636925327c671bd8e479c517a004f7566bd9"
MAX_EDGE = int(os.getenv("MAX_IMAGE_EDGE", "1024"))
MAX_NEW_TOKENS = int(os.getenv("MAX_NEW_TOKENS", "2048"))
MODEL_DTYPE = os.getenv("MODEL_DTYPE", "bfloat16")


def render_pdf(data: bytes):
    """Render the first page of a PDF as an RGB image."""
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(data)

    try:
        if len(document) == 0:
            raise ValueError("The PDF has no pages.")

        page = document[0]

        try:
            width, height = page.get_size()

            if min(width, height) <= 0:
                raise ValueError("Invalid PDF page.")

            bitmap = page.render(
                scale=min(200 / 72, MAX_EDGE / max(width, height))
            )

            try:
                image = bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()

        finally:
            page.close()

    finally:
        document.close()

    image.thumbnail(
        (MAX_EDGE, MAX_EDGE),
        Image.Resampling.LANCZOS,
    )

    if min(image.size) < 32:
        raise ValueError("Page dimensions are too small.")

    LOG.info("PDF rendered: %s", image.size)

    return image


class OCREngine:
    def load(self):
        """Load the model once when the worker starts."""
        import torch
        from transformers import (
            AutoProcessor,
            Qwen3_5ForConditionalGeneration,
        )

        if MODEL_DTYPE not in {"float32", "bfloat16"}:
            raise ValueError(
                "MODEL_DTYPE must be float32 or bfloat16."
            )

        if MAX_NEW_TOKENS <= 0:
            raise ValueError("MAX_NEW_TOKENS must be positive.")

        self.torch = torch
        self.dtype = getattr(torch, MODEL_DTYPE)

        LOG.info("Loading model: %s", MODEL_ID)
        LOG.info("Model dtype: %s", MODEL_DTYPE)
        LOG.info("CPU threads: %s", torch.get_num_threads())

        start = time.monotonic()

        self.processor = AutoProcessor.from_pretrained(
            MODEL_ID,
            revision=MODEL_REVISION,
        )

        self.model = Qwen3_5ForConditionalGeneration.from_pretrained(
            MODEL_ID,
            revision=MODEL_REVISION,
            dtype=self.dtype,
            device_map="cpu",
        ).eval()

        LOG.info(
            "Model loaded in %.2f seconds",
            time.monotonic() - start,
        )

    def extract(self, image):
        """Extract text from a rendered PDF page."""
        from transformers import (
            StoppingCriteria,
            StoppingCriteriaList,
        )

        torch = self.torch

        class LogProgress(StoppingCriteria):
            def __init__(self, prompt_length):
                self.prompt_length = prompt_length
                self.start = time.monotonic()

            def __call__(self, input_ids, scores, **kwargs):
                count = (
                    input_ids.shape[-1] - self.prompt_length
                )

                if count == 1 or count % 16 == 0:
                    elapsed = time.monotonic() - self.start

                    LOG.info(
                        "Generated %d tokens in %.2fs (%.2f tokens/s)",
                        count,
                        elapsed,
                        count / max(elapsed, 0.001),
                    )

                return torch.zeros(
                    input_ids.shape[0],
                    dtype=torch.bool,
                    device=input_ids.device,
                )

        LOG.info("Preparing image: %s", image.size)

        messages = [
            {
                "role": "user",
                "content": [{"type": "image"}],
            }
        ]

        prompt = self.processor.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=True,
            enable_thinking=False,
        )

        inputs = self.processor(
            text=[prompt],
            images=[image],
            return_tensors="pt",
        )

        inputs = {
            key: (
                value.to(device="cpu", dtype=self.dtype)
                if value.is_floating_point()
                else value.to("cpu")
            )
            for key, value in inputs.items()
        }

        prompt_length = inputs["input_ids"].shape[1]

        LOG.info("Input tokens: %d", prompt_length)
        LOG.info("Maximum output tokens: %d", MAX_NEW_TOKENS)
        LOG.info("Starting OCR inference...")

        start = time.monotonic()

        with torch.inference_mode():
            output = self.model.generate(
                **inputs,
                max_new_tokens=MAX_NEW_TOKENS,
                do_sample=False,
                use_cache=True,
                stopping_criteria=StoppingCriteriaList(
                    [LogProgress(prompt_length)]
                ),
            )

        generated = output[0, prompt_length:]

        LOG.info(
            "OCR completed: %d tokens in %.2f seconds",
            len(generated),
            time.monotonic() - start,
        )

        return {
            "text": self.processor.decode(
                generated,
                skip_special_tokens=True,
            ).strip(),
            "tokens": len(generated),
            "truncated": len(generated) >= MAX_NEW_TOKENS,
        }