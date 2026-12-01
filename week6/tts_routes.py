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
import re
import wave

import numpy as np
from flask import Blueprint, current_app, render_template, request, send_file

from tts_locale import ERRORS, LANGUAGE_NAMES, LOCALES

tts_blueprint = Blueprint("speech", __name__)
loaded_model = None
voice = None
voice_lock = Lock()
MODEL_DIR = Path(__file__).parent / "models"
DEFAULT_VOICES = {"zh": "huayan", "ko": "kss", "en": "lessac"}
SCRIPT_PATTERNS = {
    "zh": re.compile(r"[\u3400-\u9fff\U00020000-\U000323af]"),
    "ko": re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7a3]"),
    "en": re.compile(r"[a-zA-Z]"),
}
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
    "huayan": (
        "a2a2ad2739cb8a08e4fca97d6d08cd635d8333b7/zh/zh_CN/huayan/x_low/",
        "zh_CN-huayan-x_low.onnx",
        "d30b143fac66d821a1285aa013295adf5cd129d3cc11d70334e51c7b20662c37",
        "5521dcb09adf68a9bee289032f7f5af18d29bff020953429b5d223ec1f881816",
    ),
    "kss": (
        "a2a2ad2739cb8a08e4fca97d6d08cd635d8333b7/ko/ko_KR/kss/medium/",
        "ko_KR-kss-medium.onnx",
        "4c734a734ae97d708ef94f147ad920d92b625a8a195b2c045ab3064c29ee0281",
        "e48e17b31111ab49e1f2f22cd93954fb0cfdd22a5df338673ef776fd4d4d6508",
    ),
}
VOICE_OPTIONS = {
    "lessac": {"lang": "en", "gender": "female", "label": "Lessac", "model": "lessac", "speaker_id": None},
    "slt": {"lang": "en", "gender": "female", "label": "SLT", "model": "arctic", "speaker_id": 2},
    "bdl": {"lang": "en", "gender": "male", "label": "BDL", "model": "arctic", "speaker_id": 7},
    "rms": {"lang": "en", "gender": "male", "label": "RMS", "model": "arctic", "speaker_id": 1},
    "huayan": {"lang": "zh", "gender": "female", "label": "华妍", "model": "huayan", "speaker_id": None},
    "kss": {"lang": "ko", "gender": "female", "label": "KSS", "model": "kss", "speaker_id": None},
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
    lang = request.args.get("lang", "ko")
    if lang not in LOCALES:
        lang = "ko"
    voices = {voice_id: voice for voice_id, voice in VOICE_OPTIONS.items() if voice["lang"] == lang}
    return render_template(
        "tts.html",
        lang=lang,
        ui=LOCALES[lang],
        languages=LANGUAGE_NAMES,
        voices=voices,
        show_gender=len({voice["gender"] for voice in voices.values()}) > 1,
        default_voice=DEFAULT_VOICES[lang],
    )


@tts_blueprint.post("/api/tts")
def tts():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return {"error": ERRORS["ko"]["request"]}, 400
    lang = data.get("lang", "en")
    if not isinstance(lang, str) or lang not in LOCALES:
        return {"error": ERRORS["ko"]["request"]}, 400
    messages = ERRORS[lang if "lang" in data else "ko"]
    text = data.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 300:
        return {"error": messages["text"]}, 400
    if not SCRIPT_PATTERNS[lang].search(text):
        return {"error": messages["script"]}, 400
    try:
        length_scale = float(data.get("length_scale", 1.0))
    except (TypeError, ValueError):
        return {"error": messages["speed"]}, 400
    if length_scale not in (0.8, 1.0, 1.25):
        return {"error": messages["speed"]}, 400
    voice_id = data.get("voice", DEFAULT_VOICES[lang])
    choice = VOICE_OPTIONS.get(voice_id) if isinstance(voice_id, str) else None
    if choice is None or choice["lang"] != lang:
        return {"error": messages["voice"]}, 400
    effect = data.get("effect", "none")
    if not isinstance(effect, str) or effect not in LOCALES[lang]["effects"]:
        return {"error": messages["effect"]}, 400
    model_name = choice["model"]
    custom_model = os.environ.get("TTS_MODEL") if model_name == "lessac" else None
    model_path = Path(custom_model) if custom_model is not None else MODEL_DIR / MODELS[model_name][1]
    try:
        from piper import PiperVoice, SynthesisConfig
    except ImportError:
        current_app.logger.exception("Piper를 불러오지 못했습니다")
        return {"error": messages["model"]}, 503
    if not voice_lock.acquire(blocking=False):
        return {"error": messages["busy"]}, 429
    started = perf_counter()
    try:
        global loaded_model, voice
        if model_path != loaded_model:
            if not model_path.is_file() or not Path(f"{model_path}.json").is_file():
                if os.environ.get("RENDER") != "true" or custom_model is not None:
                    return {"error": messages["model"]}, 503
                try:
                    download_model(model_name)
                except (OSError, ValueError):
                    current_app.logger.exception("Piper 모델을 다운로드하지 못했습니다")
                    return {"error": messages["model"]}, 503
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
        response.headers["Content-Language"] = lang
        response.headers["X-Audio-Effect"] = effect
        response.headers["X-Processing-Ms"] = f"{(perf_counter() - started) * 1000:.1f}"
        return response
    except Exception:
        current_app.logger.exception("TTS 생성 실패")
        return {"error": messages["generate"]}, 500
    finally:
        voice_lock.release()
