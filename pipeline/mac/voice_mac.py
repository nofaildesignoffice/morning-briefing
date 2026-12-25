"""맥용 음성 기록 도우미.

pipeline/voice_server.py(HTTP 서버·Claude 정리)를 그대로 쓰고, 받아쓰기만
NVIDIA GPU용 faster-whisper 대신 Apple Silicon GPU용 mlx-whisper로 바꾼다.
실행: launchd com.nofail.morning-voice (로그인 시 자동)
"""
import gc, os, sys, threading, time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import voice_server as vs

REPO = "mlx-community/whisper-large-v3-mlx"
NAME = "large-v3 (Apple GPU)"


# MLX는 모델을 올린 스레드에서만 계산할 수 있어 GPU 작업을 한 스레드에 모은다
_gpu = ThreadPoolExecutor(max_workers=1)


def _load():
    """모델을 메모리에 올린다. 호출하는 쪽이 vs._mlock을 잡고 있다."""
    import mlx.core as mx
    from mlx_whisper.transcribe import ModelHolder
    if vs._model is None:
        t = time.time()
        vs._model = ModelHolder.get_model(REPO, mx.float16)
        vs._model_name = NAME
        vs.log("모델 로드:", NAME, f"{time.time() - t:.1f}s")
    return vs._model


def get_model():
    return _gpu.submit(_load).result()


_vad = None


def speech_only(path):
    """말소리 구간만 이어 붙인다(윈도우 버전의 vad_filter 역할). 말이 없으면 None."""
    global _vad
    import numpy as np
    import torch
    from mlx_whisper.audio import load_audio
    from silero_vad import get_speech_timestamps, load_silero_vad
    if _vad is None:
        _vad = load_silero_vad(onnx=True)
    audio = np.array(load_audio(path), dtype=np.float32)
    ts = get_speech_timestamps(torch.from_numpy(audio), _vad, sampling_rate=16000,
                               speech_pad_ms=400, min_silence_duration_ms=2000)
    return np.concatenate([audio[t["start"]:t["end"]] for t in ts]) if ts else None


def _run(audio):
    import mlx_whisper
    _load()
    return mlx_whisper.transcribe(audio, path_or_hf_repo=REPO, language="ko",
                                  condition_on_previous_text=False)


def transcribe(path):
    with vs._mlock:
        audio = speech_only(path)
        if audio is None:
            return ""
        r = _gpu.submit(_run, audio).result()
        vs._last_use = time.time()
    # 말이 없는 구간에서 지어낸 문장을 뺀다
    segs = [s["text"].strip() for s in r["segments"]
            if not (s["no_speech_prob"] > 0.6 and s["avg_logprob"] < -0.5)]
    return " ".join(segs).strip()


def _unload():
    import mlx.core as mx
    from mlx_whisper.transcribe import ModelHolder
    vs._model = None
    ModelHolder.model = ModelHolder.model_path = None
    gc.collect()
    mx.clear_cache()


def idle_unloader():
    while True:
        time.sleep(60)
        with vs._mlock:
            if vs._model is not None and time.time() - vs._last_use > vs.IDLE_UNLOAD_SEC:
                _gpu.submit(_unload).result()
                vs.log("유휴로 모델 해제")


vs.get_model, vs.transcribe, vs.idle_unloader = get_model, transcribe, idle_unloader

if __name__ == "__main__":
    threading.Thread(target=idle_unloader, daemon=True).start()
    srv = vs.ThreadingHTTPServer(("127.0.0.1", vs.PORT), vs.H)
    vs.log(f"음성 도우미(맥) 시작 http://127.0.0.1:{vs.PORT}")
    srv.serve_forever()
