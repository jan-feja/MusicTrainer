"""Compare the app's vendored Guitab network with the published ONNX export of the same weights.

    python check_guitab_onnx.py <backend/src> <GuitarSet audio_mono-mic dir> <guitab_e25.safetensors> <guitab_e25.onnx>

Result (5 Dec 2026): probabilities equal to within 1.4e-6, the same fret everywhere.
"""

import glob
import sys

sys.path.insert(0, sys.argv[1])  # the app's backend/src
import librosa
import numpy as np
import onnxruntime as ort
import torch

from music_trainer.services.guitab import SAMPLE_RATE, GuitabModel, compute_cqt

wav = sorted(glob.glob(sys.argv[2] + "/05_*solo*.wav"))[0]
y, _ = librosa.load(wav, sr=SAMPLE_RATE, mono=True)
feat = compute_cqt(y)[:432][None]
model = GuitabModel(sys.argv[3])
with torch.inference_mode():
    tab, onset = model._model(torch.from_numpy(feat))
tab = torch.softmax(tab, -1).numpy()
onset = torch.sigmoid(onset).numpy()
sess = ort.InferenceSession(sys.argv[4], providers=["CPUExecutionProvider"])
o_tab, o_onset = sess.run(["tab", "onset"], {"x": feat.astype(np.float32)})  # already probabilities
print("max |diff| fret probabilities:", float(np.abs(tab - o_tab).max()))
print("max |diff| onset probabilities:", float(np.abs(onset - o_onset).max()))
print("same argmax fret per frame/string:", float((tab.argmax(-1) == o_tab.argmax(-1)).mean()))
notes = model.transcribe(y)
print(len(y) / SAMPLE_RATE, "s ->", len(notes), "notes; first:", notes[:3])
