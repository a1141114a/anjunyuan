"""실습 2: 이미지 앱에 서버 TTS 경로를 추가합니다."""
from hashlib import file_digest
from io import BytesIO
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
from threading import Lock
from time import perf_counter
from urllib.request import urlopen
import os
import wave

import numpy as np
from flask import Blueprint, current_app, render_template, request, send_file

tts_blueprint = Blueprint("speech", __name__)
loaded_model = None
voice = None
voice_lock = Lock()
MODEL_DIR = Path(__file__).parent / "models"
DEFAULT_VOICE = "lessac"
MODEL_REPOSITORY = "https://huggingface.co/rhasspy/piper-voices/resolve/"
MODELS = {
    "lessac": (
        "9f800697ad9dfc9533f9e6191d04da0ecdd204f5/en/en_US/lessac/low/",
        "en_US-lessac-low.onnx",
        "f7d01dde371555732c4c314111ac79672b1a5ce2fc19266ab42178fd8df7f375",
        "45754dfdebb3b8661c3fc564713772deec6e064feeb5b4e9594857dc7305193a",
    ),
    "arctic": (
        "4c86fd0ec09c9f2b9a33b4da2cf8b231899eb8b1/en/en_US/arctic/medium/",
        "en_US-arctic-medium.onnx",
        "483303e294947a3ec2f910ea96093d876e1640f5772e9d89e511d6c82c667286",
        "bf71327dc9d2cd93e805f7887d519970d72c60a481f6a710c81484b7b40e1b68",
    ),
}
VOICE_OPTIONS = {
    "lessac": {"gender": "female", "label": "Lessac", "model": "lessac", "speaker_id": None},
    "slt": {"gender": "female", "label": "SLT", "model": "arctic", "speaker_id": 2},
    "bdl": {"gender": "male", "label": "BDL", "model": "arctic", "speaker_id": 7},
    "rms": {"gender": "male", "label": "RMS", "model": "arctic", "speaker_id": 1},
}
EFFECTS = {
    "none": "원음",
    "metallic": "금속음",
    "robot": "로봇 음성",
    "echo": "메아리",
}


def download_model(model_name):
    """Render에서 선택한 모델을 처음 사용할 때 준비합니다."""
    source, filename, model_hash, config_hash = MODELS[model_name]
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    for name, expected_hash in ((filename, model_hash), (f"{filename}.json", config_hash)):
        target = MODEL_DIR / name
        if target.is_file():
            continue
        temp_path = None
        try:
            with NamedTemporaryFile(dir=target.parent, delete=False) as temp:
                temp_path = Path(temp.name)
                with urlopen(MODEL_REPOSITORY + source + name, timeout=25) as response:
                    copyfileobj(response, temp)
            with temp_path.open("rb") as downloaded:
                if file_digest(downloaded, "sha256").hexdigest() != expected_hash:
                    raise OSError(f"모델 파일 체크섬 불일치: {name}")
            temp_path.replace(target)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)


def apply_audio_effect(audio, effect):
    with wave.open(audio, "rb") as source:
        params = source.getparams()
        samples = np.frombuffer(source.readframes(params.nframes), dtype="<i2").astype(np.float32)
    samples /= 32768

    if effect == "metallic":
        time = np.arange(samples.size) / params.framerate
        carrier = 0.65 * np.cos(2 * np.pi * 93 * time) + 0.35 * np.cos(2 * np.pi * 147 * time)
        processed = samples * (0.55 + 0.45 * carrier)
    elif effect == "robot":
        indices = np.arange(samples.size)
        hold = max(1, params.framerate // 3200)
        stepped = np.rint(samples[indices - indices % hold] * 64) / 64
        phase = 2 * np.pi * 42 * indices / params.framerate
        processed = 0.38 * samples + 0.62 * stepped * np.sign(np.sin(phase))
    else:
        delay = round(params.framerate * 0.14)
        processed = np.zeros(samples.size + 2 * delay, dtype=np.float32)
        processed[:samples.size] = 0.70 * samples
        processed[delay:delay + samples.size] += 0.21 * samples
        processed[2 * delay:] += 0.09 * samples

    pcm = np.clip(np.rint(processed * 32768), -32768, 32767).astype("<i2")
    result = BytesIO()
    with wave.open(result, "wb") as output:
        output.setparams(params)
        output.writeframes(pcm.tobytes())
    result.seek(0)
    return result


@tts_blueprint.get("/tts")
def tts_page():
    return render_template("tts.html", voices=VOICE_OPTIONS, default_voice=DEFAULT_VOICE, effects=EFFECTS)


@tts_blueprint.post("/api/tts")
def tts():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return {"error": "JSON 객체로 text를 보내세요."}, 400
    text = data.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 300:
        return {"error": "1~300자의 영어 문장을 입력하세요."}, 400
    if not text.isascii() or not any(char.isalpha() for char in text):
        return {"error": "기본 모델은 영어용입니다. 영문 문장으로 시험하세요."}, 400
    try:
        length_scale = float(data.get("length_scale", 1.0))
    except (TypeError, ValueError):
        return {"error": "음성 길이 배율은 숫자여야 합니다."}, 400
    if length_scale not in (0.8, 1.0, 1.25):
        return {"error": "배율은 0.8, 1.0, 1.25 중 하나입니다."}, 400
    voice_id = data.get("voice", DEFAULT_VOICE)
    if not isinstance(voice_id, str) or voice_id not in VOICE_OPTIONS:
        return {"error": "목록에서 음색을 선택하세요."}, 400
    effect = data.get("effect", "none")
    if not isinstance(effect, str) or effect not in EFFECTS:
        return {"error": "목록에서 음성 효과를 선택하세요."}, 400
    choice = VOICE_OPTIONS[voice_id]
    model_name = choice["model"]
    custom_model = os.environ.get("TTS_MODEL") if model_name == "lessac" else None
    model_path = Path(custom_model) if custom_model is not None else MODEL_DIR / MODELS[model_name][1]
    try:
        from piper import PiperVoice, SynthesisConfig
    except ImportError:
        current_app.logger.exception("Piper를 불러오지 못했습니다")
        return {"error": "음성 합성 패키지를 불러오지 못했습니다."}, 503
    if not voice_lock.acquire(blocking=False):
        return {"error": "다른 음성을 만드는 중입니다. 잠시 뒤 다시 시도하세요."}, 429
    started = perf_counter()
    try:
        global loaded_model, voice
        if model_path != loaded_model:
            if not model_path.is_file() or not Path(f"{model_path}.json").is_file():
                if os.environ.get("RENDER") != "true" or custom_model is not None:
                    return {"error": "Piper 모델과 설정 파일을 models 폴더에 준비하세요."}, 503
                try:
                    download_model(model_name)
                except (OSError, ValueError):
                    current_app.logger.exception("Piper 모델을 다운로드하지 못했습니다")
                    return {"error": "음성 모델을 준비하지 못했습니다. 잠시 뒤 다시 시도하세요."}, 503
            # 무료 인스턴스에서는 한 번에 모델 하나만 메모리에 올립니다.
            loaded_model = None
            voice = None
            voice = PiperVoice.load(model_path)
            loaded_model = model_path
        buffer = BytesIO()
        with wave.open(buffer, "wb") as wav_file:
            voice.synthesize_wav(
                text.strip(),
                wav_file,
                syn_config=SynthesisConfig(length_scale=length_scale, speaker_id=choice["speaker_id"]),
            )
        buffer.seek(0)
        if effect != "none":
            buffer = apply_audio_effect(buffer, effect)
        response = send_file(buffer, mimetype="audio/wav", download_name="speech.wav", max_age=0)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Voice"] = voice_id
        response.headers["X-Audio-Effect"] = effect
        response.headers["X-Processing-Ms"] = f"{(perf_counter() - started) * 1000:.1f}"
        return response
    except Exception:
        current_app.logger.exception("TTS 생성 실패")
        return {"error": "음성을 만들지 못했습니다. 서버 터미널에서 오류를 확인하세요."}, 500
    finally:
        voice_lock.release()
