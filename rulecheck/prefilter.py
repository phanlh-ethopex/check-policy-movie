"""Bước 4: lọc sơ bộ MIỄN PHÍ trên máy (NudeNet + CLIP + Whisper + từ khóa).

Model nào không cài được sẽ tự bỏ qua. Nếu không có model hình ảnh nào, mọi frame
bị coi là "gắn cờ" (an toàn: vẫn gửi đủ, chỉ mất phần tiết kiệm của bước này).
"""
import logging
import re
from collections import Counter
from pathlib import Path

from . import config as C
from .frames import mmss

log = logging.getLogger("prefilter")

# lớp NudeNet -> ngưỡng điểm
NUDE_CLASSES = {
    "FEMALE_BREAST_EXPOSED": 0.35, "FEMALE_GENITALIA_EXPOSED": 0.35,
    "MALE_GENITALIA_EXPOSED": 0.35, "BUTTOCKS_EXPOSED": 0.40, "ANUS_EXPOSED": 0.35,
    "MALE_BREAST_EXPOSED": 0.55, "FEMALE_BREAST_COVERED": 0.65, "BELLY_EXPOSED": 0.70,
}

CLIP_RISK = {
    "sexual": [
        "a sex scene in bed", "a woman in lingerie", "a person undressing",
        "a shirtless man in an intimate scene", "a close-up of deep cleavage",
        "a couple kissing passionately on a bed", "see-through lace underwear",
    ],
    "violent": [
        "a bleeding open wound", "blood splattered on the floor", "a dead body",
        "a gun pointed at a person's head", "a knife cutting a wrist",
        "a person on a cliff edge about to jump", "a baby being thrown away",
        "a person being strangled", "a child tied up with tape over the mouth",
        "a monster tearing a person apart", "a bloody car crash",
    ],
}
CLIP_SAFE = [
    "people talking in an office", "a family having dinner", "a couple talking on the street",
    "a person sitting in a car", "a business meeting", "people at a party",
    "a person walking in a hallway", "a close-up of a face talking",
    "a conversation in a hospital room", "an argument between two people",
    "a person in an evening dress", "a scenic city view",
]


class Prefilter:
    def __init__(self):
        self.nude = self.clip = self.whisper = None
        self.kw = self._load_keywords()
        if C.DISABLE_PREFILTER:
            log.warning("Prefilter tắt: mọi frame sẽ được gửi ở lưới 4x4.")
            return
        try:
            from nudenet import NudeDetector
            self.nude = NudeDetector()
            if C.NUDE_COREML:
                import onnxruntime as ort
                import nudenet
                if "CoreMLExecutionProvider" in ort.get_available_providers():
                    self.nude.onnx_session = ort.InferenceSession(
                        str(Path(nudenet.__file__).parent / "320n.onnx"),
                        providers=["CoreMLExecutionProvider", "CPUExecutionProvider"])
        except Exception as e:
            log.warning("NudeNet không dùng được: %s", e)
        try:
            self._load_clip()
        except Exception as e:
            log.warning("CLIP không dùng được: %s", e)
        self._whisper_tried = False  # Whisper chỉ nạp khi có tập không có phụ đề rời

    # ---------- loaders ----------
    def _load_clip(self):
        import torch
        import torch.nn.functional as F
        from transformers import CLIPModel, CLIPProcessor
        self._torch, self._F = torch, F
        torch.set_num_threads(C.threads_per_worker())
        dev = C.CLIP_DEVICE
        if dev == "auto":
            dev = "mps" if torch.backends.mps.is_available() else "cpu"
        ov_dev = dev.split(":", 1)[1].upper() if dev.lower().startswith("ov:") else None
        dev = "cpu" if ov_dev else dev
        self.dev = dev
        self.clip = CLIPModel.from_pretrained(C.CLIP_MODEL).eval().to(dev)
        self._ov = self._load_ov_vision(ov_dev) if ov_dev else None
        self.proc = CLIPProcessor.from_pretrained(C.CLIP_MODEL)
        self.prompts, self.prompt_cat = [], []
        for cat, ps in CLIP_RISK.items():
            self.prompts += ps; self.prompt_cat += [cat] * len(ps)
        self.prompts += CLIP_SAFE; self.prompt_cat += ["safe"] * len(CLIP_SAFE)
        with torch.no_grad():
            t = self.proc(text=self.prompts, return_tensors="pt", padding=True).to(dev)
            self.text_emb = F.normalize(self.clip.get_text_features(**t), dim=-1)

    def _load_ov_vision(self, device):
        """CLIP_DEVICE=ov:GPU / ov:CPU: phần ảnh của CLIP chạy qua OpenVINO (iGPU Intel hoặc CPU),
        đỡ CPU trên máy không có GPU dùng được với torch. Lỗi thì quay về torch CPU."""
        try:
            import openvino as ov
            torch = self._torch

            class _Vision(torch.nn.Module):
                def __init__(s, m):
                    super().__init__(); s.m = m

                def forward(s, x):
                    return s.m.get_image_features(pixel_values=x)

            with torch.no_grad():
                m = ov.convert_model(_Vision(self.clip), example_input=torch.zeros(2, 3, 224, 224),
                                     input=[(-1, 3, 224, 224)])
            cfg = {"PERFORMANCE_HINT": "THROUGHPUT"}
            if device == "CPU":
                cfg["INFERENCE_NUM_THREADS"] = C.threads_per_worker()
                cfg["PERFORMANCE_HINT"] = "LATENCY"
            if C.CLIP_OV_PRECISION:
                cfg["INFERENCE_PRECISION_HINT"] = C.CLIP_OV_PRECISION
            cm = ov.Core().compile_model(m, device, cfg)
            log.info("CLIP chạy qua OpenVINO trên %s", device)
            return cm
        except Exception as e:
            log.warning("OpenVINO cho CLIP không dùng được (%s) -> dùng torch CPU", e)
            return None

    def _load_keywords(self):
        p = Path(C.KEYWORDS_FILE)
        if not p.exists():
            return None
        words = [w.strip() for w in p.read_text(encoding="utf-8").splitlines()
                 if w.strip() and not w.startswith("#")]
        if not words:
            return None
        return re.compile("|".join(rf"(?<!\w){re.escape(w)}(?!\w)" for w in words), re.I)

    @property
    def has_vision(self):
        return self.nude is not None or self.clip is not None

    # ---------- scoring ----------
    def _clip_scores(self, paths):
        from PIL import Image
        torch, F = self._torch, self._F
        out = []
        for i in range(0, len(paths), 32):
            ims = [Image.open(p).convert("RGB") for p in paths[i:i + 32]]
            with torch.no_grad():
                x = self.proc(images=ims, return_tensors="pt")["pixel_values"].to(self.dev)
                if self._ov is not None:  # mỗi lượt 1 infer request riêng -> an toàn khi nhiều luồng
                    feats = torch.from_numpy(self._ov.create_infer_request().infer([x.numpy()])[0])
                    img = F.normalize(feats, dim=-1)
                    probs = (100 * img @ self.text_emb.T).softmax(-1)
                else:
                    with self._mps_lock():
                        img = F.normalize(self.clip.get_image_features(pixel_values=x), dim=-1)
                        probs = (100 * img @ self.text_emb.T).softmax(-1).cpu()
            for row in probs.tolist():
                s = Counter()
                for p, cat in zip(row, self.prompt_cat):
                    s[cat] += p
                out.append(s)
        return out

    def _mps_lock(self):
        """CLIP trên GPU (mps) không an toàn khi nhiều luồng gọi cùng lúc -> mỗi lúc 1 lượt."""
        import contextlib
        import threading
        if getattr(self, "dev", "cpu") == "cpu":
            return contextlib.nullcontext()
        return self.__dict__.setdefault("_glock", threading.Lock())

    def _gpu_lock(self):
        """mlx-whisper: mỗi lúc 1 lượt trên GPU."""
        import threading
        return self.__dict__.setdefault("_mlock", threading.Lock())

    def _load_whisper(self):
        import threading
        lock = self.__dict__.setdefault("_wlock", threading.Lock())
        with lock:
            if self._whisper_tried or C.DISABLE_PREFILTER:
                return
            self._whisper_tried = True
            if C.WHISPER_BACKEND in ("mlx", "hybrid"):
                try:
                    import mlx_whisper
                    self.mlx = mlx_whisper
                    if C.WHISPER_BACKEND == "mlx":
                        self.whisper = "mlx"
                        return
                except Exception as e:
                    log.warning("mlx-whisper không dùng được (%s) -> dùng faster-whisper", e)
            try:
                from faster_whisper import WhisperModel
                # num_workers = số luồng gọi transcribe() cùng lúc; cpu_threads = lõi cho mỗi lượt
                self.whisper = WhisperModel(C.WHISPER_MODEL, device=C.WHISPER_DEVICE,
                                            compute_type="int8" if C.WHISPER_DEVICE == "cpu" else "float16",
                                            cpu_threads=C.threads_per_worker(),
                                            num_workers=max(1, C.WORKERS))
            except Exception as e:
                log.warning("faster-whisper không dùng được: %s", e)

    def transcribe(self, audio):
        if not getattr(self, "_whisper_tried", True):
            self._load_whisper()
        if not self.whisper or not audio:
            return []
        if self.whisper == "mlx":  # chỉ dùng GPU: các luồng xếp hàng
            with self._gpu_lock():
                return self._mlx(audio)
        if getattr(self, "mlx", None):  # hybrid: GPU đang rảnh thì dùng GPU, không thì CPU (chạy song song)
            lk = self._gpu_lock()
            if lk.acquire(blocking=False):
                try:
                    return self._mlx(audio)
                finally:
                    lk.release()
        segs, _ = self.whisper.transcribe(audio, vad_filter=True, language=C.WHISPER_LANG,
                                          beam_size=C.WHISPER_BEAM)
        return [{"start": s.start, "end": s.end, "text": s.text.strip()} for s in segs]

    def _mlx(self, audio):
        """mlx-whisper (GPU) không có VAD -> bỏ đoạn im lặng/nhạc (no_speech_prob) và câu lặp."""
        r = self.mlx.transcribe(audio, path_or_hf_repo=C.MLX_WHISPER_MODEL, language=C.WHISPER_LANG,
                                condition_on_previous_text=False, no_speech_threshold=0.6,
                                compression_ratio_threshold=2.0)
        out, prev = [], None
        for s in r.get("segments") or []:
            t = s["text"].strip()
            if t and t != prev and s.get("no_speech_prob", 0) < 0.6:
                out.append({"start": s["start"], "end": s["end"], "text": t})
            prev = t
        return out

    def flag(self, kept, segs):
        for it in kept:
            it["reasons"] = []
        if not self.has_vision:
            for it in kept:
                it["reasons"].append("no_prefilter")
        if self.nude:
            for it in kept:
                for det in self.nude.detect(it["path"]):
                    thr = NUDE_CLASSES.get(det.get("class"))
                    if thr is not None and det.get("score", 0) >= thr:
                        it["reasons"].append(f"nude:{det['class']}")
        if self.clip:
            for it, s in zip(kept, self._clip_scores([k["path"] for k in kept])):
                for cat in CLIP_RISK:
                    if s[cat] >= C.CLIP_THRESHOLD:
                        it["reasons"].append(f"clip:{cat}")
        if self.kw:
            for s in segs:
                if self.kw.search(s["text"]):
                    s["hit"] = True
                    for it in kept:
                        if it["t"] <= s["end"] + 3 and it["t_end"] >= s["start"] - 3:
                            it["reasons"].append("speech")

    def select(self, kept):
        idx = {i for i, it in enumerate(kept) if it["reasons"]}
        exp = {j for i in idx for j in range(i - C.NEIGHBORS, i + C.NEIGHBORS + 1)
               if 0 <= j < len(kept)}
        return [kept[i] for i in sorted(exp)], [kept[i] for i in range(len(kept)) if i not in exp]

    @staticmethod
    def summary(flagged):
        c = Counter(r.split(":")[0] + (":" + r.split(":")[1] if r.startswith("clip") else "")
                    for it in flagged for r in it.get("reasons", []))
        return ", ".join(f"{k}×{v}" for k, v in c.most_common()) or "không gắn cờ"

    @staticmethod
    def format_transcript(segs):
        lines = [f"[{mmss(s['start'])}]{'(!)' if s.get('hit') else ''} {s['text']}" for s in segs]
        txt = "\n".join(lines)
        if len(txt) <= C.TRANSCRIPT_MAX_CHARS:
            return txt
        hits = [i for i, s in enumerate(segs) if s.get("hit")]
        if not hits:  # không câu nào trúng từ khóa: gửi phần đầu
            return txt[:C.TRANSCRIPT_MAX_CHARS]
        n = C.TRANSCRIPT_CONTEXT
        keep = sorted({j for i in hits for j in range(i - n, i + n + 1) if 0 <= j < len(lines)})
        out, prev = [], -1
        for j in keep:
            if j != prev + 1:
                out.append("…")
            out.append(lines[j])
            prev = j
        return "\n".join(out)[:C.TRANSCRIPT_MAX_CHARS]
