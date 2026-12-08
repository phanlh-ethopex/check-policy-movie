"""So sánh backend model trên 1 tập (samples/bench/fr_ep1)."""
import sys, time, glob, logging
sys.path.insert(0, '.')
logging.basicConfig(level=logging.WARNING)
from pathlib import Path
from rulecheck import frames as F
d = Path("samples/bench/fr_ep1")
fr = sorted(glob.glob(str(d / "frames/f_*.jpg")))
if not fr:
    F.extract_frames(d / "ep.mp4", d); fr = sorted(glob.glob(str(d / "frames/f_*.jpg")))
audio = F.extract_audio(d / "ep.mp4", d)
which = sys.argv[1]
if which == "nude":
    import onnxruntime as ort, nudenet
    from nudenet import NudeDetector
    for prov in (["CPUExecutionProvider"], ["CoreMLExecutionProvider", "CPUExecutionProvider"]):
        det = NudeDetector()
        det.onnx_session = ort.InferenceSession(str(Path(nudenet.__file__).parent / "320n.onnx"), providers=prov)
        det.detect(fr[0])
        t = time.time(); a = [det.detect(p) for p in fr]; t1 = time.time() - t
        print(prov[0], f"{t1:.2f}s for {len(fr)}", sum(len(x) for x in a), "dets")
elif which == "clip":
    import torch
    from transformers import CLIPModel, CLIPProcessor
    from PIL import Image
    proc = CLIPProcessor.from_pretrained("openai/clip-vit-base-patch32")
    for dev in ("cpu", "mps"):
        m = CLIPModel.from_pretrained("openai/clip-vit-base-patch32").eval().to(dev)
        def run():
            out = []
            for i in range(0, len(fr), 32):
                ims = [Image.open(p).convert("RGB") for p in fr[i:i + 32]]
                with torch.no_grad():
                    x = proc(images=ims, return_tensors="pt")["pixel_values"].to(dev)
                    out.append(m.get_image_features(pixel_values=x).cpu())
            return torch.cat(out)
        run(); t = time.time(); e = run(); print(dev, f"{time.time() - t:.2f}s", e.shape)
elif which == "whisper":
    from faster_whisper import WhisperModel
    import mlx_whisper
    w = WhisperModel("base", device="cpu", compute_type="int8", cpu_threads=4)
    for vad in (True,):
        t = time.time(); s, _ = w.transcribe(audio, vad_filter=vad, beam_size=1); s = list(s)
        print(f"faster-whisper base cpu vad={vad} {time.time() - t:.2f}s", len(" ".join(x.text for x in s).split()), "words")
    for repo in ("mlx-community/whisper-base-mlx", "mlx-community/whisper-small-mlx", "mlx-community/whisper-large-v3-turbo"):
        mlx_whisper.transcribe(audio, path_or_hf_repo=repo)  # warm/download
        t = time.time(); r = mlx_whisper.transcribe(audio, path_or_hf_repo=repo)
        print(f"mlx {repo.split('/')[1]} {time.time() - t:.2f}s", len(r["text"].split()), "words |", r["text"][:160])
