"""
Voice "fingerprint" without PyTorch: the Resemblyzer speaker encoder (3-layer LSTM, 256-d embeddings,
Apache-2.0, resemble-ai/Resemblyzer) re-implemented in plain numpy. The weights live in voice_encoder.npz.

Light enough for an old Mac: a 2-second phrase takes a few tens of milliseconds.
"""
from __future__ import annotations

from pathlib import Path

import time

import numpy as np

SR = 16000
N_FFT = 400            # 25 ms
HOP = 160              # 10 ms
N_MELS = 40
PARTIAL = 160          # frames per partial utterance (1.6 s)
_W = None
_MEL = None
_WIN = None


def _weights():
    global _W
    if _W is None:
        d = np.load(Path(__file__).with_name("voice_encoder.npz"))
        _W = {k: d[k].astype(np.float32) for k in d.files}
    return _W


def _hz_to_mel(f):
    f = np.asarray(f, dtype=np.float64)
    f_sp = 200.0 / 3
    mel = f / f_sp
    min_log_hz = 1000.0
    min_log_mel = min_log_hz / f_sp
    logstep = np.log(6.4) / 27.0
    return np.where(f >= min_log_hz, min_log_mel + np.log(np.maximum(f, 1e-10) / min_log_hz) / logstep, mel)


def _mel_to_hz(m):
    m = np.asarray(m, dtype=np.float64)
    f_sp = 200.0 / 3
    freqs = f_sp * m
    min_log_hz = 1000.0
    min_log_mel = min_log_hz / f_sp
    logstep = np.log(6.4) / 27.0
    return np.where(m >= min_log_mel, min_log_hz * np.exp(logstep * (m - min_log_mel)), freqs)


def _mel_filters():
    """Same filterbank as librosa.filters.mel(sr=16000, n_fft=400, n_mels=40) (Slaney scale and norm)."""
    global _MEL
    if _MEL is None:
        fftfreqs = np.linspace(0, SR / 2, 1 + N_FFT // 2)
        mel_f = _mel_to_hz(np.linspace(_hz_to_mel(0.0), _hz_to_mel(SR / 2), N_MELS + 2))
        fdiff = np.diff(mel_f)
        ramps = mel_f[:, None] - fftfreqs[None, :]
        w = np.zeros((N_MELS, len(fftfreqs)))
        for i in range(N_MELS):
            lower = -ramps[i] / fdiff[i]
            upper = ramps[i + 2] / fdiff[i + 1]
            w[i] = np.maximum(0, np.minimum(lower, upper))
        w *= (2.0 / (mel_f[2:N_MELS + 2] - mel_f[:N_MELS]))[:, None]
        _MEL = w.astype(np.float32)
    return _MEL


def mel_spectrogram(wav: np.ndarray) -> np.ndarray:
    """(frames, 40) power mel spectrogram, like librosa.feature.melspectrogram (center=True)."""
    global _WIN
    if _WIN is None:
        _WIN = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(N_FFT) / N_FFT)).astype(np.float32)   # periodic Hann
    y = np.pad(wav.astype(np.float32), (N_FFT // 2, N_FFT // 2), mode="constant")
    n = 1 + (len(y) - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(n)[:, None]
    spec = np.abs(np.fft.rfft(y[idx] * _WIN, axis=1)) ** 2
    return (spec.astype(np.float32) @ _mel_filters().T).astype(np.float32)


def _normalize_volume(wav: np.ndarray, target_dbfs: float = -30) -> np.ndarray:
    rms = np.sqrt(np.mean((wav * 32767) ** 2)) + 1e-9
    change = target_dbfs - 20 * np.log10(rms / 32767)
    return wav * (10 ** (change / 20)) if change > 0 else wav


def _trim_silences(wav: np.ndarray) -> np.ndarray:
    """Energy-based version of Resemblyzer's VAD trimming: drop the long quiet parts."""
    win = 480                                                      # 30 ms
    n = len(wav) // win
    if n < 4:
        return wav
    frames = wav[: n * win].reshape(n, win)
    e = np.sqrt(np.mean(frames ** 2, axis=1))
    thr = max(np.percentile(e, 20) * 2.5, e.max() * 0.06)
    voiced = e > thr
    k = np.ones(7)                                                 # keep a little around each voiced bit
    voiced = np.convolve(voiced.astype(float), k, mode="same") > 0
    out = frames[voiced].reshape(-1)
    return out if len(out) > SR * 0.5 else wav


def _sigmoid(x):
    return 1.0 / (1.0 + np.exp(-np.clip(x, -40, 40)))


def _lstm_last_hidden(x: np.ndarray) -> np.ndarray:
    """x: (batch, time, 40) → last hidden state of the top layer (batch, 256). PyTorch gate order i, f, g, o."""
    W = _weights()
    h_seq = x
    for layer in range(3):
        wih, whh = W[f"lstm.weight_ih_l{layer}"], W[f"lstm.weight_hh_l{layer}"]
        b = W[f"lstm.bias_ih_l{layer}"] + W[f"lstm.bias_hh_l{layer}"]
        B, T, _ = h_seq.shape
        H = whh.shape[1]
        xw = h_seq @ wih.T + b                                     # (B, T, 4H)
        h = np.zeros((B, H), np.float32)
        c = np.zeros((B, H), np.float32)
        outs = np.empty((B, T, H), np.float32)
        for t in range(T):
            g = xw[:, t] + h @ whh.T
            i, f, gg, o = g[:, :H], g[:, H:2 * H], g[:, 2 * H:3 * H], g[:, 3 * H:]
            c = _sigmoid(f) * c + _sigmoid(i) * np.tanh(gg)
            h = _sigmoid(o) * np.tanh(c)
            outs[:, t] = h
            if t % 16 == 15:
                time.sleep(0.001)          # let the voice playback run: no stutter on an old Mac
        h_seq = outs
    return h_seq[:, -1]


def embed(wav: np.ndarray, rate: float = 1.3, min_coverage: float = 0.75) -> np.ndarray | None:
    """wav: float audio at 16 kHz in -1..1 → L2-normalised 256-d voice embedding (None if too short)."""
    wav = np.asarray(wav, dtype=np.float32)
    if wav.ndim > 1:
        wav = wav[:, 0]
    wav = _trim_silences(_normalize_volume(wav))
    if len(wav) < SR * 0.5:
        return None
    # partial utterances of 1.6 s, like Resemblyzer.compute_partial_slices
    spf = HOP
    n_frames = int(np.ceil((len(wav) + 1) / spf))
    step = int(np.round((SR / rate) / spf))
    starts = list(range(0, max(1, n_frames - PARTIAL + step + 1), step))
    last = starts[-1]
    if (len(wav) - last * spf) / (PARTIAL * spf) < min_coverage and len(starts) > 1:
        starts = starts[:-1]
    need = (starts[-1] + PARTIAL) * spf
    if need >= len(wav):
        wav = np.pad(wav, (0, need - len(wav)))
    mel = mel_spectrogram(wav)
    if mel.shape[0] < starts[-1] + PARTIAL:
        mel = np.pad(mel, ((0, starts[-1] + PARTIAL - mel.shape[0]), (0, 0)))
    mels = np.stack([mel[s:s + PARTIAL] for s in starts])
    W = _weights()
    hid = _lstm_last_hidden(mels)
    e = np.maximum(0, hid @ W["linear.weight"].T + W["linear.bias"])
    e = e / (np.linalg.norm(e, axis=1, keepdims=True) + 1e-9)
    raw = e.mean(axis=0)
    return (raw / (np.linalg.norm(raw) + 1e-9)).astype(np.float32)
