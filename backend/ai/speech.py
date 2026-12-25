"""Speech-to-text for web voice messages (faster-whisper, CPU)."""
import logging

log = logging.getLogger(__name__)

_whisper_model = None


def load_whisper():
    """Load Whisper once at startup. The app keeps working (text only) if it fails."""
    global _whisper_model
    try:
        from faster_whisper import WhisperModel
        # Multilingual Whisper base model, CPU int8.
        _whisper_model = WhisperModel(
            "base", device="cpu", compute_type="int8",
            cpu_threads=4, num_workers=1
        )
        log.info("Whisper ready: base model, CPU int8.")
    except Exception as exc:
        _whisper_model = None
        log.warning("Whisper unavailable; text chat remains active: %s", exc)
def is_ready() -> bool:
    return _whisper_model is not None


def transcribe(audio_path: str):
    """Return (transcript, info) for an audio file. info has .language and .language_probability."""
    segments, info = _whisper_model.transcribe(
        audio_path, task="transcribe", language=None, beam_size=5,
        temperature=0.0, vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
        condition_on_previous_text=False,
        initial_prompt=(
            "Indian clothing shop conversation in English, Hindi or Hinglish. "
            "Fashion words: kurti, kurta, shirt, T-shirt, jeans, trousers, "
            "dress, hoodie, colour, size, price, rupees, stock, cotton. "
            "Phrases: mujhe chahiye, dikha dijiye, kitne ka hai, available hai kya."
        ),
        no_speech_threshold=0.6, log_prob_threshold=-1.0,
        compression_ratio_threshold=2.4
    )
    transcript = " ".join(s.text.strip() for s in segments if s.text and s.text.strip()).strip()
    return transcript, info
