"""PDF rendering and CPU-only LightOnOCR inference."""
import os

from PIL import Image

MODEL_ID = "lightonai/LightOnOCR-3-0.8B"
MODEL_REVISION = "36d8636925327c671bd8e479c517a004f7566bd9"
MAX_EDGE = int(os.getenv("MAX_IMAGE_EDGE", "1024"))
MAX_NEW_TOKENS = 2048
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
            # Cap the render size, preserving the page's aspect ratio.
            bitmap = page.render(scale=min(200 / 72, MAX_EDGE / max(width, height)))
            try:
                image = bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        document.close()

    image.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)
    if min(image.size) < 32:
        raise ValueError("Page dimensions are too small.")
    return image


class OCREngine:
    def load(self):
        # Import and load in the background so the HTTP listener can start
        # before the model is downloaded and initialized.
        import torch
        from transformers import AutoProcessor, Qwen3_5ForConditionalGeneration

        if MODEL_DTYPE not in {"float32", "bfloat16"}:
            raise ValueError("MODEL_DTYPE must be float32 or bfloat16.")
        self.torch = torch
        self.dtype = getattr(torch, MODEL_DTYPE)
        self.processor = AutoProcessor.from_pretrained(MODEL_ID, revision=MODEL_REVISION)
        self.model = Qwen3_5ForConditionalGeneration.from_pretrained(
            MODEL_ID, revision=MODEL_REVISION, dtype=self.dtype, device_map="cpu"
        ).eval()

    def extract(self, image):
        # LightOnOCR expects an image-only user message for plain transcription.
        messages = [{"role": "user", "content": [{"type": "image"}]}]
        prompt = self.processor.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True,
            enable_thinking=False,
        )
        inputs = self.processor(text=[prompt], images=[image], return_tensors="pt")
        inputs = {
            key: value.to(device="cpu", dtype=self.dtype)
            if value.is_floating_point() else value.to("cpu")
            for key, value in inputs.items()
        }
        with self.torch.inference_mode():
            output = self.model.generate(
                **inputs, max_new_tokens=MAX_NEW_TOKENS,
                do_sample=False,
            )
        generated = output[0, inputs["input_ids"].shape[1]:]
        return {
            "text": self.processor.decode(generated, skip_special_tokens=True).strip(),
            "tokens": len(generated),
            "truncated": len(generated) >= MAX_NEW_TOKENS,
        }
