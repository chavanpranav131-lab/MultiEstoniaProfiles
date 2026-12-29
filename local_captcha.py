"""
Lightweight CPU ONNX CAPTCHA solver for broneering.mfa.ee
Reusable for both live testing and check.py hybrid integration.
"""
import io
import json
import os
import time
import numpy as np
import onnxruntime as ort
ort.set_default_logger_severity(3)
from PIL import Image

IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


class LocalCaptchaSolver:
    def __init__(self, model_path="models/captcha_model.onnx", charset_path="models/charset.json"):
        if not os.path.exists(model_path):
            raise FileNotFoundError(f"ONNX model not found: {model_path}")
        if not os.path.exists(charset_path):
            raise FileNotFoundError(f"Charset file not found: {charset_path}")

        with open(charset_path, "r", encoding="utf-8") as f:
            meta = json.load(f)

        self.chars = meta["charset"]
        self.idx_to_char = {i + 1: c for i, c in enumerate(self.chars)}  # 0 = CTC blank
        self.expected_len = meta.get("expected_length", 6)
        self.img_w = meta.get("img_w", 192)
        self.img_h = meta.get("img_h", 64)

        self.session = ort.InferenceSession(model_path, providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name

    def _preprocess(self, png_bytes: bytes) -> np.ndarray:
        img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
        img = img.resize((self.img_w, self.img_h), Image.BILINEAR)
        arr = np.asarray(img, dtype=np.float32) / 255.0
        arr = (arr - IMAGENET_MEAN) / IMAGENET_STD
        return arr.transpose(2, 0, 1)[None, ...]  # (1, 3, 64, 192)

    @staticmethod
    def _softmax(x: np.ndarray) -> np.ndarray:
        e = np.exp(x - np.max(x, axis=-1, keepdims=True))
        return e / np.sum(e, axis=-1, keepdims=True)

    def solve(self, png_bytes: bytes):
        """Returns (predicted_text, min_char_confidence, latency_ms)."""
        t0 = time.perf_counter()
        inp = self._preprocess(png_bytes)
        logits = self.session.run(None, {self.input_name: inp})[0][0]  # (T, C)
        latency_ms = (time.perf_counter() - t0) * 1000.0

        probs = self._softmax(logits)
        seq = logits.argmax(axis=1).tolist()

        chars = []
        char_confs = []
        prev = -1
        for t, idx in enumerate(seq):
            if idx != 0 and idx != prev:
                chars.append(self.idx_to_char[idx])
                char_confs.append(float(probs[t, idx]))
            prev = idx

        text = "".join(chars)
        min_conf = min(char_confs) if char_confs else 0.0
        return text, min_conf, latency_ms