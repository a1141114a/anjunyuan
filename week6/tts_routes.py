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

from flask import Blueprint, current_app, render_template, request, send_file

tts_blueprint = Blueprint("speech", __name__)
voice = None
voice_lock = Lock()
DEFAULT_MODEL = Path(__file__).parent / "models" / "en_US-lessac-low.onnx"
MODEL = Path(os.environ.get("TTS_MODEL", DEFAULT_MODEL))
MODEL_URL = (
    "https://huggingface.co/rhasspy/piper-voices/resolve/"
    "9f800697ad9dfc9533f9e6191d04da0ecdd204f5/en/en_US/lessac/low/"
)
MODEL_FILES = {
    "en_US-lessac-low.onnx": "f7d01dde371555732c4c314111ac79672b1a5ce2fc19266ab42178fd8df7f375",
    "en_US-lessac-low.onnx.json": "45754dfdebb3b8661c3fc564713772deec6e064feeb5b4e9594857dc7305193a",
}


def download_model():
    """Render의 인스턴스가 깨어난 뒤 첫 요청에서 기본 모델을 준비합니다."""
    MODEL.parent.mkdir(parents=True, exist_ok=True)
    for filename, expected_hash in MODEL_FILES.items():
        target = MODEL.parent / filename
        if target.is_file():
            continue
        temp_path = None
        try:
            with NamedTemporaryFile(dir=target.parent, delete=False) as temp:
                temp_path = Path(temp.name)
                with urlopen(MODEL_URL + filename, timeout=25) as response:
                    copyfileobj(response, temp)
            with temp_path.open("rb") as downloaded:
                if file_digest(downloaded, "sha256").hexdigest() != expected_hash:
                    raise OSError(f"모델 파일 체크섬 불일치: {filename}")
            temp_path.replace(target)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)


@tts_blueprint.get("/tts")
def tts_page():
    return render_template("tts.html")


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
    try:
        from piper import PiperVoice, SynthesisConfig
    except ImportError:
        current_app.logger.exception("Piper를 불러오지 못했습니다")
        return {"error": "음성 합성 패키지를 불러오지 못했습니다."}, 503
    if not voice_lock.acquire(blocking=False):
        return {"error": "다른 음성을 만드는 중입니다. 잠시 뒤 다시 시도하세요."}, 429
    started = perf_counter()
    try:
        global voice
        if voice is None:
            if not MODEL.is_file() or not Path(f"{MODEL}.json").is_file():
                if os.environ.get("RENDER") != "true" or "TTS_MODEL" in os.environ:
                    return {"error": "Piper 모델과 설정 파일을 models 폴더에 준비하세요."}, 503
                try:
                    download_model()
                except (OSError, ValueError):
                    current_app.logger.exception("Piper 모델을 다운로드하지 못했습니다")
                    return {"error": "음성 모델을 준비하지 못했습니다. 잠시 뒤 다시 시도하세요."}, 503
            voice = PiperVoice.load(MODEL)
        buffer = BytesIO()
        with wave.open(buffer, "wb") as wav_file:
            voice.synthesize_wav(text.strip(), wav_file,
                                 syn_config=SynthesisConfig(length_scale=length_scale))
        buffer.seek(0)
        response = send_file(buffer, mimetype="audio/wav", download_name="speech.wav", max_age=0)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Processing-Ms"] = f"{(perf_counter() - started) * 1000:.1f}"
        return response
    except Exception:
        current_app.logger.exception("TTS 생성 실패")
        return {"error": "음성을 만들지 못했습니다. 서버 터미널에서 오류를 확인하세요."}, 500
    finally:
        voice_lock.release()
