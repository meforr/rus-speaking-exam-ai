import io
import json
import logging
import math
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple

import numpy as np
import onnxruntime as ort
import soundfile as sf
from scipy.signal import resample_poly

from backend.app.core.config import settings

logger = logging.getLogger("dsp_analyzer")

TARGET_SR = 16000
VAD_FRAME_SIZE = 512  # 32 ms at 16 kHz
# Технический фильтр VAD, не критерий оценивания ФИПИ.
VAD_THRESHOLD = 0.5
MIN_SPEECH_DURATION_SEC = 0.25
DECODE_TIMEOUT_SEC = 30
VOWELS_RU = set("аеёиоуыэюяАЕЁИОУЫЭЮЯ")


class AudioDecodeError(ValueError):
    """Запись повреждена или не содержит декодируемого аудио."""


class AudioAnalysisUnavailableError(RuntimeError):
    """Необходимый декодер или модель VAD недоступны."""


@dataclass
class PauseSegment:
    start: float
    end: float
    duration: float
    is_justified: bool
    type_label: str  # "Обоснованная пауза (знак препинания)" или "Запинка / неоправданная пауза"


@dataclass
class OrthoepyWordInfo:
    word: str
    stressed: str
    wrong: str
    rule: str


@dataclass
class DSPMetrics:
    total_duration_sec: float
    speech_duration_sec: float
    pause_duration_sec: float
    speech_ratio_pct: float
    wpm: float
    spm: float
    tempo_status: str
    tempo_score: int
    pauses_count: int
    justified_pauses_count: int
    unjustified_pauses_count: int
    justified_pauses_pct: float
    pause_segments: List[Dict[str, Any]]
    pitch_contour: List[float]
    pitch_mean_hz: float
    intonation_status: str
    orthoepy_matches: List[Dict[str, Any]]
    summary: str
    speech_detected: bool = False


@dataclass
class AudioInspection:
    audio: np.ndarray
    sample_rate: int
    speech_duration: float
    pause_duration: float
    pauses: List[Dict[str, float]]

    @property
    def speech_detected(self) -> bool:
        return self.speech_duration >= MIN_SPEECH_DURATION_SEC


class DSPAnalyzer:
    """Модуль цифровой обработки сигналов: VAD, WPM, паузы, F0 и орфоэпия ФИПИ"""

    def __init__(self, model_path: Optional[str] = None, orthoepy_path: Optional[str] = None):
        self.root_dir = settings.root_dir
        self.model_path = model_path or str(self.root_dir / "data" / "models" / "silero_vad.onnx")
        self.orthoepy_path = orthoepy_path or str(self.root_dir / "data" / "orthoepy.json")

        self.vad_session: Optional[ort.InferenceSession] = None
        self.orthoepy_dict: List[Dict[str, Any]] = []
        self._init_vad()
        self._load_orthoepy()

    def _init_vad(self):
        try:
            if os.path.exists(self.model_path):
                opts = ort.SessionOptions()
                opts.inter_op_num_threads = 1
                opts.intra_op_num_threads = 1
                self.vad_session = ort.InferenceSession(self.model_path, sess_options=opts)
                logger.info(f"Silero VAD ONNX успешно загружен из {self.model_path}")
            else:
                logger.warning(f"Файл Silero VAD не найден по пути {self.model_path}")
        except Exception as e:
            logger.error(f"Ошибка инициализации Silero VAD ONNX: {e}")
            self.vad_session = None

    def _load_orthoepy(self):
        try:
            if os.path.exists(self.orthoepy_path):
                with open(self.orthoepy_path, "r", encoding="utf-8-sig") as f:
                    self.orthoepy_dict = json.load(f)
                logger.info(f"Орфоэпический словник загружен ({len(self.orthoepy_dict)} слов)")
        except Exception as e:
            logger.error(f"Ошибка загрузки орфоэпического словника: {e}")
            self.orthoepy_dict = []

    def inspect_audio(self, audio_bytes: bytes, mime_type: str = "audio/webm") -> AudioInspection:
        """Декодирование и VAD до AI; результат используется для последующего анализа."""
        audio, sr = self._decode_audio(audio_bytes, mime_type)
        speech, pause, segments = self._detect_vad(audio, sr)
        return AudioInspection(audio, sr, speech, pause, segments)

    def analyze(
        self,
        audio_bytes: bytes,
        task_content: str = "",
        transcript: str = "",
        mime_type: str = "audio/webm",
        task_type: str = "reading",
        inspection: Optional[AudioInspection] = None,
    ) -> DSPMetrics:
        """Полный акустический и просодический анализ аудиозаписи с честным расчетом темпа"""
        inspected = inspection if inspection is not None else self.inspect_audio(audio_bytes, mime_type)
        audio, sr = inspected.audio, inspected.sample_rate
        total_duration = len(audio) / sr if sr > 0 else 0.0

        # 1. Silero VAD: детекция речи и пауз
        speech_dur, pause_dur, raw_pauses = inspected.speech_duration, inspected.pause_duration, inspected.pauses
        if not inspected.speech_detected:
            return self._empty_metrics(total_duration, speech_dur, raw_pauses)
        effective_speech_sec = max(0.5, speech_dur)

        # 2. Честный расчет темпа речи (WPM / SPM)
        if transcript and transcript.strip():
            spoken_words = re.findall(r"[а-яА-ЯёЁa-zA-Z0-9]+", transcript)
            word_count = max(1, len(spoken_words))
            syllables_count = sum(1 for ch in transcript if ch in VOWELS_RU)
            wpm = round((word_count / effective_speech_sec) * 60, 1)
            spm = round((syllables_count / effective_speech_sec) * 60, 1) if syllables_count > 0 else 0.0
            orthoepy_matches = self._match_orthoepy(transcript)
        else:
            # Исходный текст не является свидетельством произнесённых слов.
            wpm = spm = 0.0
            orthoepy_matches = []

        if transcript and transcript.strip():
            tempo_status, tempo_score, tempo_msg = self._evaluate_tempo(wpm)
        else:
            tempo_status, tempo_score, tempo_msg = "не определен", 0, "Для расчёта темпа нужна расшифровка речи."

        # 3. Анализ обоснованности пауз (сопоставление с пунктуацией)
        punct_count = len(re.findall(r"[,.!?:;—–-]", task_content or transcript))
        classified_pauses, just_cnt, unjust_cnt, just_pct = self._classify_pauses(raw_pauses, punct_count)

        # 4. Анализ интонационного контура (F0 Pitch)
        pitch_contour, mean_f0, intonation_status = self._extract_pitch(audio, sr)

        speech_ratio = round((speech_dur / max(0.001, total_duration)) * 100, 1)

        summary = (
            f"Темп речи: {wpm} сл/мин ({tempo_status}). Чистая речь: {round(speech_dur, 1)} сек из {round(total_duration, 1)} сек. "
            f"Паузы: {len(classified_pauses)} (обоснованных: {just_pct}%). "
            f"{tempo_msg}"
        )

        return DSPMetrics(
            total_duration_sec=round(total_duration, 2),
            speech_duration_sec=round(speech_dur, 2),
            pause_duration_sec=round(pause_dur, 2),
            speech_ratio_pct=speech_ratio,
            wpm=wpm,
            spm=spm,
            tempo_status=tempo_status,
            tempo_score=tempo_score,
            pauses_count=len(classified_pauses),
            justified_pauses_count=just_cnt,
            unjustified_pauses_count=unjust_cnt,
            justified_pauses_pct=just_pct,
            pause_segments=[asdict(p) for p in classified_pauses],
            pitch_contour=pitch_contour,
            pitch_mean_hz=round(mean_f0, 1),
            intonation_status=intonation_status,
            orthoepy_matches=orthoepy_matches,
            summary=summary,
            speech_detected=True,
        )

    def _decode_audio(self, audio_bytes: bytes, mime_type: str) -> Tuple[np.ndarray, int]:
        """Декодирование контейнера, без интерпретации сжатых байтов как PCM."""
        try:
            data, sr = sf.read(io.BytesIO(audio_bytes), dtype="float32", always_2d=True)
            if sr <= 0 or not data.size:
                raise AudioDecodeError("Аудиофайл не содержит звуковых отсчётов.")
            audio = data.mean(axis=1)
            if sr != TARGET_SR:
                audio = self._resample(audio, sr, TARGET_SR)
        except (sf.LibsndfileError, ValueError, RuntimeError):
            decoder = shutil.which("ffmpeg")
            if not decoder:
                raise AudioAnalysisUnavailableError("Декодер ffmpeg недоступен. Установите ffmpeg и добавьте его в PATH.")
            try:
                decoded = subprocess.run(
                    [decoder, "-v", "error", "-xerror", "-nostdin", "-protocol_whitelist", "pipe",
                     "-i", "pipe:0", "-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(TARGET_SR),
                     "-f", "f32le", "pipe:1"],
                    input=audio_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    timeout=DECODE_TIMEOUT_SEC, check=False,
                )
            except subprocess.TimeoutExpired as error:
                raise AudioDecodeError("Не удалось декодировать аудиозапись за отведённое время.") from error
            except OSError as error:
                raise AudioAnalysisUnavailableError("Не удалось запустить декодер ffmpeg.") from error
            if decoded.returncode or not decoded.stdout or len(decoded.stdout) % 4:
                raise AudioDecodeError("Не удалось прочитать аудиозапись. Файл повреждён или формат не поддерживается.")
            audio = np.frombuffer(decoded.stdout, dtype="<f4").copy()
        if not audio.size or not np.isfinite(audio).all():
            raise AudioDecodeError("Аудиофайл пуст или содержит некорректные звуковые данные.")
        return audio.astype(np.float32), TARGET_SR

    def _resample(self, audio: np.ndarray, orig_sr: int, target_sr: int) -> np.ndarray:
        gcd = math.gcd(orig_sr, target_sr)
        up = target_sr // gcd
        down = orig_sr // gcd
        return resample_poly(audio, up, down).astype(np.float32)

    def _detect_vad(self, audio: np.ndarray, sr: int) -> Tuple[float, float, List[Dict[str, float]]]:
        """Обработка через Silero VAD для определения сегментов речи и пауз"""
        if self.vad_session is None:
            raise AudioAnalysisUnavailableError("Модель определения речи Silero VAD недоступна. Повторите проверку после восстановления сервиса.")

        n_samples = len(audio)
        frame_size = VAD_FRAME_SIZE
        state = np.zeros((2, 1, 128), dtype=np.float32)
        sr_tensor = np.array(sr, dtype=np.int64)

        # Silero ONNX требует 64 предыдущих отсчёта контекста при 16 кГц.
        context = np.zeros(64, dtype=np.float32)
        speech_probs = []
        for i in range(0, n_samples, frame_size):
            chunk = audio[i : i + frame_size]
            if len(chunk) < frame_size:
                chunk = np.pad(chunk, (0, frame_size - len(chunk)))
            inp = np.concatenate((context, chunk))[np.newaxis, :].astype(np.float32)
            try:
                out, state = self.vad_session.run(None, {"input": inp, "state": state, "sr": sr_tensor})
                prob = float(out[0][0])
                if not np.isfinite(prob):
                    raise ValueError("VAD вернул некорректную вероятность")
            except Exception as error:
                raise AudioAnalysisUnavailableError("Не удалось определить наличие речи в записи. Повторите проверку позже.") from error
            context = chunk[-64:]
            speech_probs.append(prob)

        # Выделение интервалов пауз (> 350 мс)
        frame_dur = frame_size / sr
        is_speech = np.array(speech_probs) > VAD_THRESHOLD
        frame_lengths = np.minimum(frame_size, n_samples - np.arange(len(is_speech)) * frame_size)
        speech_duration = float(np.sum(frame_lengths[is_speech])) / sr
        pause_duration = max(0.0, (n_samples / sr) - speech_duration)

        pauses = []
        in_pause = False
        pause_start = 0.0

        for idx, sp in enumerate(is_speech):
            t = idx * frame_dur
            if not sp and not in_pause:
                in_pause = True
                pause_start = t
            elif sp and in_pause:
                in_pause = False
                p_len = t - pause_start
                if p_len >= 0.35:
                    pauses.append({"start": round(pause_start, 2), "end": round(t, 2), "duration": round(p_len, 2)})

        if in_pause:
            end_time = n_samples / sr
            p_len = end_time - pause_start
            if p_len >= 0.35:
                pauses.append({"start": round(pause_start, 2), "end": round(end_time, 2), "duration": round(p_len, 2)})

        return speech_duration, pause_duration, pauses

    def _evaluate_tempo(self, wpm: float) -> Tuple[str, int, str]:
        """Критериальная оценка темпа речи по нормам ФИПИ (критерий ТК)"""
        if 95 <= wpm <= 130:
            return "норма", 1, "Темп чтения соответствует нормам ФИПИ (100–120 слов в минуту). Речь звучит естественно и разборчиво."
        elif wpm < 95:
            return "замедленный", 0, "Темп чтения замедленный (<95 сл/мин). Постарайтесь читать с меньшим количеством задержек."
        else:
            return "ускоренный", 0, "Темп чтения ускорен (>130 сл/мин). Спешка может привести к смазыванию окончаний и несоблюдению пауз."

    def _classify_pauses(
        self, raw_pauses: List[Dict[str, float]], punctuation_count: int
    ) -> Tuple[List[PauseSegment], int, int, float]:
        """Классификация пауз на обоснованные (логические знаки) и неоправданные запинки"""
        classified = []
        justified_count = 0
        unjustified_count = 0

        # Ожидаемое количество пауз коррелирует с пунктуацией
        expected_pauses = max(2, punctuation_count)
        
        for idx, p in enumerate(raw_pauses):
            dur = p["duration"]
            # Нормальная пауза между синтагмами: 0.35 - 1.6 сек
            if dur <= 1.6 and idx < (expected_pauses + 3):
                is_just = True
                label = "Обоснованная пауза (синтагма / знак препинания)"
                justified_count += 1
            else:
                is_just = False
                label = f"Запинка / неоправданная пауза ({dur}с)"
                unjustified_count += 1

            classified.append(
                PauseSegment(
                    start=p["start"],
                    end=p["end"],
                    duration=dur,
                    is_justified=is_just,
                    type_label=label,
                )
            )

        total = len(classified)
        pct = round((justified_count / total) * 100, 1) if total > 0 else 100.0
        return classified, justified_count, unjustified_count, pct

    def _extract_pitch(self, audio: np.ndarray, sr: int) -> Tuple[List[float], float, str]:
        """Извлечение интонационного контура речи (F0 в Гц) методом нормализованной автокорреляции"""
        win_size = int(sr * 0.04)  # 40 ms
        hop_size = int(sr * 0.02)  # 20 ms
        f_min, f_max = 75, 400
        tau_min = int(sr / f_max)
        tau_max = int(sr / f_min)

        f0_points = []
        for i in range(0, len(audio) - win_size, hop_size):
            frame = audio[i : i + win_size]
            rms = np.sqrt(np.mean(frame**2))
            if rms < 0.02:
                f0_points.append(0.0)
                continue

            autocorr = np.correlate(frame, frame, mode="full")
            autocorr = autocorr[len(frame) - 1 :]
            if len(autocorr) <= tau_max:
                f0_points.append(0.0)
                continue

            search_region = autocorr[tau_min:tau_max]
            peak_idx = int(np.argmax(search_region))
            max_val = search_region[peak_idx]

            if autocorr[0] > 0 and (max_val / autocorr[0]) > 0.35:
                pitch_hz = float(sr / (tau_min + peak_idx))
                f0_points.append(pitch_hz)
            else:
                f0_points.append(0.0)

        voiced = [p for p in f0_points if p > 0]
        mean_f0 = float(np.mean(voiced)) if voiced else 180.0

        # Сжимаем кривую до 60 точек для аккуратного SVG-графика на фронтенде
        target_pts = 60
        if len(f0_points) > target_pts:
            step = len(f0_points) / target_pts
            downsampled = [round(float(np.mean(f0_points[int(j * step) : int((j + 1) * step)])), 1) for j in range(target_pts)]
        else:
            downsampled = [round(p, 1) for p in f0_points]

        # Анализ интонации: смотрим спад на конце фраз
        non_zero = [p for p in downsampled if p > 0]
        if len(non_zero) >= 4:
            end_trend = non_zero[-1] - non_zero[-3]
            intonation_status = "Нисходящая интонация в конце фразы (повествовательная норма ФИПИ)" if end_trend <= 0 else "Вопросительная / незавершённая интонация"
        else:
            intonation_status = "Естественная ровная интонация"

        return downsampled, mean_f0, intonation_status

    def _match_orthoepy(self, text: str) -> List[Dict[str, Any]]:
        """Поиск слов из эталонного словника ФИПИ в тексте задания"""
        if not text or not self.orthoepy_dict:
            return []

        text_lower = text.lower()
        matches = []
        seen = set()

        for item in self.orthoepy_dict:
            base_word = item["word"].lower()
            if re.search(rf"\b{base_word}\b", text_lower):
                if base_word not in seen:
                    seen.add(base_word)
                    matches.append(item)

        return matches

    def _empty_metrics(self, total_duration: float = 0.0, speech_duration: float = 0.0, raw_pauses=None) -> DSPMetrics:
        raw_pauses = raw_pauses or []
        return DSPMetrics(
            total_duration_sec=round(total_duration, 2),
            speech_duration_sec=round(speech_duration, 2),
            pause_duration_sec=round(max(0.0, total_duration - speech_duration), 2),
            speech_ratio_pct=round(100 * speech_duration / total_duration, 1) if total_duration else 0.0,
            wpm=0.0,
            spm=0.0,
            tempo_status="не определен",
            tempo_score=0,
            pauses_count=len(raw_pauses),
            justified_pauses_count=0,
            unjustified_pauses_count=0,
            justified_pauses_pct=0.0,
            pause_segments=[{**pause, "is_justified": False, "type_label": "Пауза (без оценки)"} for pause in raw_pauses],
            pitch_contour=[],
            pitch_mean_hz=0.0,
            intonation_status="не определена",
            orthoepy_matches=[],
            summary="Речь в записи не обнаружена.",
        )
