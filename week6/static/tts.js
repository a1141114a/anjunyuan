let audioURL = null;
let decodedAudio = null;
const form = document.querySelector("#tts-form");
const controls = document.querySelector("#tts-controls");
const status = document.querySelector("#tts-status");
const result = document.querySelector("#tts-result");
const canvas = document.querySelector("#waveform");
const audio = document.querySelector("#audio");
const download = document.querySelector("#wav-download");
const lang = document.documentElement.lang;
const messages = JSON.parse(document.querySelector("#tts-messages").textContent);
const genderSelect = document.querySelector("#voice-gender");
const voiceSelect = document.querySelector("#voice");
const effectSelect = document.querySelector("#audio-effect");
const voiceOptions = Array.from(voiceSelect.options);
const lastVoiceByGender = new Map();

function updateVoiceOptions() {
  const gender = genderSelect.value;
  const options = voiceOptions.filter((option) => option.dataset.gender === gender);
  voiceSelect.replaceChildren(...options);
  voiceSelect.value = lastVoiceByGender.get(gender) || options[0].value;
}

if (genderSelect) {
  updateVoiceOptions();
  genderSelect.addEventListener("change", updateVoiceOptions);
  voiceSelect.addEventListener("change", () => {
    lastVoiceByGender.set(genderSelect.value, voiceSelect.value);
  });
}

document.querySelectorAll("[data-guide]").forEach((button) => {
  button.addEventListener("click", () => {
    document.querySelector("#text").value = button.dataset.guide;
    document.querySelectorAll("[data-guide]").forEach((place) => {
      place.setAttribute("aria-pressed", String(place === button));
    });
    status.textContent = messages.guide;
  });
});

function drawWaveform(buffer) {
  const pixelRatio = window.devicePixelRatio || 1;
  const width = Math.max(1, Math.round(canvas.clientWidth * pixelRatio));
  const height = Math.round(240 * pixelRatio);
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  const samples = buffer.getChannelData(0);
  const middle = height / 2;
  const step = Math.max(1, Math.ceil(samples.length / width));

  ctx.fillStyle = "#eaf3ff";
  ctx.fillRect(0, 0, width, height);
  ctx.strokeStyle = "#9fb6ca";
  ctx.beginPath();
  ctx.moveTo(0, middle);
  ctx.lineTo(width, middle);
  ctx.stroke();
  ctx.strokeStyle = "#245f94";
  ctx.lineWidth = Math.max(1, pixelRatio);
  ctx.beginPath();
  for (let x = 0; x < width; x++) {
    let minimum = 1;
    let maximum = -1;
    const end = Math.min(samples.length, (x + 1) * step);
    for (let i = x * step; i < end; i++) {
      minimum = Math.min(minimum, samples[i]);
      maximum = Math.max(maximum, samples[i]);
    }
    if (end <= x * step) break;
    ctx.moveTo(x, middle - maximum * middle * 0.9);
    ctx.lineTo(x, middle - minimum * middle * 0.9);
  }
  ctx.stroke();
}

window.addEventListener("resize", () => {
  if (decodedAudio) drawWaveform(decodedAudio);
});

form.addEventListener("submit", async function (event) {
  event.preventDefault();
  const data = {
    text: document.querySelector("#text").value,
    lang,
    voice: voiceSelect.value,
    effect: effectSelect.value,
    length_scale: Number(document.querySelector("#length-scale").value)
  };
  const voiceLabel = [genderSelect, voiceSelect, effectSelect]
    .filter(Boolean)
    .map((select) => select.selectedOptions[0].textContent)
    .join(" · ");
  audio.pause();
  audio.removeAttribute("src");
  audio.load();
  audio.hidden = true;
  download.hidden = true;
  result.hidden = true;
  decodedAudio = null;
  if (audioURL) URL.revokeObjectURL(audioURL);
  audioURL = null;
  controls.disabled = true;
  status.textContent = messages.processing;

  try {
    const response = await fetch("/api/tts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data)
    });
    if (!response.ok) {
      let message = "HTTP " + response.status;
      if ((response.headers.get("Content-Type") || "").includes("application/json")) {
        const error = await response.json();
        message = error.error || message;
      }
      throw new Error(message);
    }
    if (!(response.headers.get("Content-Type") || "").includes("audio/wav")) {
      throw new Error(messages.unexpected);
    }
    const blob = await response.blob();
    const context = new (window.AudioContext || window.webkitAudioContext)();
    let buffer;
    try {
      buffer = await context.decodeAudioData(await blob.arrayBuffer());
    } finally {
      await context.close();
    }
    if (!Number.isFinite(buffer.duration) || buffer.duration <= 0) {
      throw new Error(messages.invalid_duration);
    }
    const processingTime = response.headers.get("X-Processing-Ms");
    document.querySelector("#tts-time").textContent =
      processingTime ? processingTime + " ms" : messages.unavailable;
    document.querySelector("#tts-duration").textContent = buffer.duration.toFixed(2) + messages.seconds;
    document.querySelector("#tts-size").textContent = (blob.size / 1024).toFixed(1) + " KiB";
    document.querySelector("#tts-result-voice").textContent = voiceLabel;
    result.hidden = false;
    decodedAudio = buffer;
    drawWaveform(buffer);
    audioURL = URL.createObjectURL(blob);
    audio.src = audioURL;
    audio.hidden = false;
    download.href = audioURL;
    download.hidden = false;
    status.textContent = messages.complete;
  } catch (error) {
    result.hidden = true;
    decodedAudio = null;
    status.textContent = messages.failed + " " + error.message;
  } finally {
    controls.disabled = false;
  }
});
