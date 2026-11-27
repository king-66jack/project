import glob
import json
import os

import numpy as np
import soundfile as sf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
files = sorted(glob.glob(os.path.join(ROOT, "workspace", "smart_work", "clips", "*.wav")))
ds = json.load(open(os.path.join(ROOT, "workspace", "smart_work", "decisions.json"), encoding="utf-8"))

rows = []
for f in files:
    d, sr = sf.read(f)
    if len(d) == 0:
        continue
    peak = float(np.abs(d).max())
    rms = float(np.sqrt((d ** 2).mean()))
    crest = peak / max(rms, 1e-8)
    idx = int(os.path.basename(f)[:-4])
    rows.append((idx, peak, rms, crest, len(d) / sr))

print("clips", len(rows))
hi = [r for r in rows if r[1] > 0.9]
print("peak > 0.9:", len(hi))
for r in hi[:40]:
    d = ds[r[0]]
    print(f"  line {r[0]+1:4d} peak={r[1]:.3f} dur={r[4]:.2f}s nat={d['natural']} | {d['used'][:28]}")

sp = [r for r in rows if r[3] > 8]
print("crest > 8:", len(sp))
for r in sp[:20]:
    d = ds[r[0]]
    print(f"  line {r[0]+1:4d} crest={r[3]:.1f} peak={r[1]:.3f} dur={r[4]:.2f}s | {d['used'][:28]}")
