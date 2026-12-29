"""
Lightweight CPU ONNX CAPTCHA solver for broneering.mfa.ee
Pre-warmed at startup with tuned CPU thread count for minimal first-solve latency.
"""
import io
import json
import os
import time
import numpy as np
import onnxruntime as ort
from PIL import Image

ort.set_default_logger_severity(3)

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

        sess_opts = ort.SessionOptions()
        sess_opts.intra_op_num_threads = min(2, os.cpu_count() or 2)
        sess_opts.inter_op_num_threads = 1
        sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

        self.session = ort.InferenceSession(
            model_path,
            sess_options=sess_opts,
            providers=["CPUExecutionProvider"],
        )
        self.input_name = self.session.get_inputs()[0].name

        # Warm up execution graph so the very first live CAPTCHA runs at ~5-10ms instead of ~24ms
        dummy = np.zeros((1, 3, self.img_h, self.img_w), dtype=np.float32)
        self.session.run(None, {self.input_name: dummy})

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