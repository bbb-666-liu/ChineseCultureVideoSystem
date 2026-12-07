"""
modules/audio/tts_generator.py — 逐镜多语种 TTS

先按镜头合成配音，拿到精确时长后再锁定视频片段时长（TTS-first），
从源头保证音画同步。edge-tts 提供词级边界，gTTS/静音为兜底。
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from io import BytesIO
from typing import Callable

import config
from core.errors import MediaError
from core.models import AudioAsset, Storyboard
from modules.editing.ffmpeg_utils import media_duration, run_ffmpeg
from utils.file_manager import FileManager

logger = logging.getLogger(__name__)


@dataclass
class TTSResult:
    path: str = ""
    duration_s: float = 0.0
    word_boundaries: list[dict] = field(default_factory=list)
    alignment: str = "word"          # word | estimated | silent
    voice: str = ""
    error: str = ""


class ShotTTSGenerator:
    def __init__(self, max_workers: int = 6):
        self.max_workers = max(1, max_workers)

    # ---------------- 单镜合成 ----------------
    def synthesize_shot(self, text: str, lang: str, out_path: str,
                        voice: str | None = None) -> TTSResult:
        text = (text or "").strip()
        estimated = self.estimate_duration(text, lang)
        voice = voice or config.EDGE_TTS_LANG_CODE.get(lang, "en-US-JennyNeural")
        os.makedirs(os.path.dirname(out_path), exist_ok=True)

        # 1) edge-tts + 词级边界
        try:
            result = self._edge_tts_generate(text, lang, out_path, voice)
            if result.path:
                return result
        except Exception as exc:
            logger.warning("edge-tts 失败 (%s/%s): %s", lang, os.path.basename(out_path), exc)

        # 2) gTTS（无词级边界）
        try:
            result = self._gtts_generate(text, lang, out_path)
            if result.path:
                return result
        except Exception as exc:
            logger.warning("gTTS 失败 (%s/%s): %s", lang, os.path.basename(out_path), exc)

        # 3) 静音轨兜底：保证时间线可继续，QC 会标记 warn
        try:
            self._silent_audio(out_path, max(1.0, estimated))
            duration = media_duration(out_path) or estimated
            return TTSResult(path=out_path, duration_s=duration, word_boundaries=[],
                             alignment="silent", voice=voice,
                             error="edge-tts 与 gTTS 均失败，使用静音轨")
        except Exception as exc:
            logger.error("静音兜底也失败: %s", exc)
            return TTSResult(path="", duration_s=estimated, word_boundaries=[],
                             alignment="silent", voice=voice, error=str(exc))

    # ---------------- 批量合成 ----------------
    def synthesize_all(self, storyboard: Storyboard, job_dir: str,
                       progress_cb: Callable[[dict], None] | None = None
                       ) -> dict[str, dict[int, AudioAsset]]:
        progress_cb = progress_cb or (lambda event: None)
        languages = list(storyboard.languages)
        shots = storyboard.ordered_shots()
        results: dict[str, dict[int, AudioAsset]] = {lang: {} for lang in languages}

        tasks = []
        for lang in languages:
            audio_dir = os.path.join(job_dir, "audio", lang)
            os.makedirs(audio_dir, exist_ok=True)
            for shot in shots:
                out_path = os.path.join(audio_dir, f"{shot.shot_id}.mp3")
                text = shot.narration_for(lang)
                tasks.append((lang, shot, text, out_path))

        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            future_map = {
                pool.submit(self.synthesize_shot, text, lang, out_path): (lang, shot, out_path)
                for lang, shot, text, out_path in tasks
            }
            done = 0
            for future in as_completed(future_map):
                lang, shot, out_path = future_map[future]
                done += 1
                try:
                    result = future.result()
                except Exception as exc:
                    logger.exception("TTS 任务异常: %s/%s", lang, shot.shot_id)
                    result = TTSResult(path="", duration_s=self.estimate_duration(
                        shot.narration_for(lang), lang), error=str(exc))
                asset = AudioAsset(
                    shot_index=shot.index,
                    shot_id=shot.shot_id,
                    lang=lang,
                    path=result.path,
                    duration_s=result.duration_s,
                    word_boundaries=result.word_boundaries,
                    alignment=result.alignment,
                    voice=result.voice,
                    error=result.error,
                )
                results[lang][shot.index] = asset
                # 写出词级边界
                if result.path:
                    words_path = os.path.splitext(out_path)[0] + ".words.json"
                    FileManager.atomic_write_json(words_path, result.word_boundaries)
                progress_cb({
                    "type": "tts", "lang": lang, "shot_index": shot.index,
                    "shot_id": shot.shot_id, "done": done, "total": len(tasks),
                    "duration_s": result.duration_s, "alignment": result.alignment,
                    "error": result.error,
                })

        # 写出每语种时长汇总
        for lang in languages:
            durations = {
                str(idx): {
                    "shot_id": a.shot_id,
                    "duration_s": round(a.duration_s, 3),
                    "alignment": a.alignment,
                }
                for idx, a in results[lang].items()
            }
            FileManager.atomic_write_json(
                os.path.join(job_dir, "audio", lang, "durations.json"), durations
            )
        return results

    # ---------------- 时长锁定 ----------------
    @staticmethod
    def lock_durations(storyboard: Storyboard,
                       audio_by_lang: dict[str, dict[int, AudioAsset]]) -> list[str]:
        """按所有语种中最长配音锁定每个镜头的时长，返回警告列表。"""
        warnings: list[str] = []
        for shot in storyboard.ordered_shots():
            durations = []
            for lang, per_shot in audio_by_lang.items():
                asset = per_shot.get(shot.index)
                if asset and asset.duration_s:
                    durations.append(asset.duration_s)
            if not durations:
                continue
            longest = max(durations)
            slot = math.ceil(longest + config.SHOT_SECONDS_PADDING)
            slot = max(config.SHOT_SECONDS_MIN, min(config.SHOT_SECONDS_MAX, slot))
            if longest > config.TTS_MAX_SHOT_SECONDS:
                warnings.append(
                    f"{shot.shot_id} 最长配音 {longest:.1f}s 超过安全上限 "
                    f"{config.TTS_MAX_SHOT_SECONDS:.1f}s，已截到 12s 并标记复核"
                )
                shot.needs_review = True
            shot.duration_s = float(slot)
            logger.info("镜头 %s 时长锁定为 %ds（最长配音 %.2fs）",
                        shot.shot_id, slot, longest)
        return warnings

    # ---------------- 估算 ----------------
    @staticmethod
    def estimate_duration(text: str, lang: str) -> float:
        rate = config.SPEECH_CHARS_PER_SECOND.get(lang, 10.0)
        chars = len([c for c in (text or "") if not c.isspace()])
        return max(1.0, round(chars / max(0.1, rate), 3))

    # ---------------- edge-tts ----------------
    def _edge_tts_generate(self, text: str, lang: str, out_path: str,
                           voice: str) -> TTSResult:
        if not text:
            raise ValueError("空文本")
        return asyncio.run(self._edge_tts_async(text, lang, out_path, voice))

    async def _edge_tts_async(self, text: str, lang: str, out_path: str,
                              voice: str) -> TTSResult:
        import edge_tts  # 延迟导入，便于无网络/未安装时走兜底

        boundaries: list[dict] = []
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            communicate = edge_tts.Communicate(text, voice)
            with open(tmp_path, "wb") as f:
                async for chunk in communicate.stream():
                    ctype = chunk.get("type")
                    if ctype == "audio":
                        f.write(chunk.get("data", b""))
                    elif ctype in ("WordBoundary", "SentenceBoundary"):
                        offset = int(chunk.get("offset", 0) or 0)
                        duration = int(chunk.get("duration", 0) or 0)
                        boundaries.append({
                            "text": chunk.get("text", ""),
                            "start_ms": offset // 10000,
                            "end_ms": (offset + duration) // 10000,
                        })

            if os.path.getsize(tmp_path) < 1000:
                raise MediaError("edge-tts 输出过小")
            with open(tmp_path, "rb") as f:
                FileManager.atomic_write_bytes(out_path, f.read())
            duration = media_duration(out_path)
            if duration <= 0:
                duration = self.estimate_duration(text, lang)
            return TTSResult(path=out_path, duration_s=duration,
                             word_boundaries=boundaries, alignment="word", voice=voice)
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    # ---------------- gTTS ----------------
    def _gtts_generate(self, text: str, lang: str, out_path: str) -> TTSResult:
        if not text:
            raise ValueError("空文本")
        from gtts import gTTS
        from gtts.lang import tts_langs

        tts_lang = config.TTS_LANG_CODE.get(lang, lang)
        supported = tts_langs()
        if tts_lang not in supported:
            tts_lang = lang if lang in supported else "en"
        tts = gTTS(text=text, lang=tts_lang, slow=False)
        buf = BytesIO()
        tts.write_to_fp(buf)
        FileManager.atomic_write_bytes(out_path, buf.getvalue())
        duration = media_duration(out_path)
        if duration <= 0:
            duration = self.estimate_duration(text, lang)
        logger.info("gTTS 兜底成功: %s (%.2fs)", out_path, duration)
        return TTSResult(path=out_path, duration_s=duration, word_boundaries=[],
                         alignment="estimated")

    # ---------------- 静音 ----------------
    @staticmethod
    def _silent_audio(out_path: str, duration_s: float) -> str:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        run_ffmpeg([
            "-f", "lavfi", "-i", "anullsrc=channel_layout=mono:sample_rate=24000",
            "-t", f"{max(1.0, duration_s):.2f}",
            "-c:a", "libmp3lame", "-b:a", "64k",
            out_path,
        ], timeout=60)
        return out_path
