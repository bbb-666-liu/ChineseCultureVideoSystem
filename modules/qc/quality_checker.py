"""
modules/qc/quality_checker.py — 成片质量检查

检查项：
  - 容器/流：video + audio、H.264/AAC、faststart
  - 规格：分辨率、帧率、时长、镜头数
  - 动态性：freezedetect / blackdetect（降级镜头放宽为警告）
  - 音频：loudnorm 响度读数、是否有音轨
  - 音画同步：逐镜配音起点 vs 视频起点（来自时间线）
  - 字幕：每镜至少一个 cue，cue 落在镜头区间内
  - 降级：显式标记与比例

所有检查只读取文件/时间线，不修改成片。单项异常降级为 warn，避免 QC 自身阻断发布。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

import config
from core.models import QCCheck, Timeline
from modules.editing.ffmpeg_utils import run_ffmpeg, stream_summary

_FREEZE_RE = re.compile(r"freeze_start:\s*([\d.]+)")
_BLACK_RE = re.compile(r"black_start:\s*([\d.]+)")
_LOUDNESS_RE = re.compile(r"Input Integrated:\s*(-?[\d.]+)\s*LUFS")
_PEAK_RE = re.compile(r"Input True Peak:\s*(-?[\d.]+)\s*dBTP")


@dataclass
class QCSummary:
    checks: list[QCCheck] = field(default_factory=list)
    blocking: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)

    def add(self, check: QCCheck) -> None:
        self.checks.append(check)
        if check.status == "fail" and check.severity == "blocking":
            self.blocking.append(check.detail or check.name)
        elif check.status == "warn":
            self.warnings.append(check.detail or check.name)


class QualityChecker:
    def __init__(self, ffmpeg_timeout: int = 240):
        self.ffmpeg_timeout = ffmpeg_timeout

    # ------------------------------------------------------------------
    def check(self, output_path: str, timeline: Timeline | None, *,
              expected_width: int, expected_height: int,
              target_duration_s: float, expected_shots: int,
              degraded_shots: list[str],
              padded_shots: list[str] | None = None) -> QCSummary:
        summary = QCSummary()
        summary.metrics["path"] = output_path
        try:
            info = stream_summary(output_path)
        except Exception as exc:
            summary.add(QCCheck(
                check_id="container", name="容器与媒体流", status="fail",
                severity="blocking", detail=f"无法解析成片: {exc}",
            ))
            return summary

        summary.metrics.update(info)

        # ---- 容器 / 流 ----
        container = QCCheck(check_id="container", name="容器与媒体流",
                            metrics=info)
        if not info["has_video"]:
            container.status = "fail"
            container.severity = "blocking"
            container.detail = "缺少视频流"
        elif not info["has_audio"]:
            container.status = "fail"
            container.severity = "blocking"
            container.detail = "缺少音频流"
        elif info["video_codec"] not in {"h264", "hevc"}:
            container.status = "warn"
            container.detail = f"视频编码为 {info['video_codec'] or '未知'}"
        else:
            container.detail = f"{info['video_codec']}/{info['audio_codec']}"
        summary.add(container)
        if container.status == "fail":
            return summary

        # ---- 规格 ----
        spec = QCCheck(check_id="spec", name="成片规格", metrics=info)
        problems: list[str] = []
        if (info["width"], info["height"]) != (expected_width, expected_height):
            problems.append(f"分辨率 {info['width']}x{info['height']} != "
                            f"{expected_width}x{expected_height}")
        if info["fps"] and abs(info["fps"] - config.VIDEO_FPS) > 0.6:
            problems.append(f"帧率 {info['fps']} != {config.VIDEO_FPS}")
        if problems:
            spec.status = "fail"
            spec.severity = "blocking"
            spec.detail = "；".join(problems)
        else:
            spec.detail = (f"{info['width']}x{info['height']} "
                           f"{info['fps']}fps {info['duration_s']:.1f}s")
        summary.add(spec)

        # ---- 配置时长（配音可能合法地拉长镜头，只告警不阻断） ----
        summary.add(self._check_duration_target(info["duration_s"],
                                                target_duration_s))

        # ---- faststart ----
        summary.add(self._check_faststart(output_path))

        # ---- 动态性 ----
        dynamic = self._check_dynamic(output_path, degraded_shots,
                                      padded_shots or [])
        if dynamic:
            summary.add(dynamic)

        # ---- 响度 ----
        loudness = self._check_loudness(output_path)
        if loudness:
            summary.add(loudness)

        # ---- 时间线 / 音画同步 / 字幕 ----
        if timeline:
            summary.add(self._check_av_sync(timeline))
            summary.add(self._check_subtitles(timeline))
            shots = len(timeline.video_track)
            summary.add(QCCheck(
                check_id="shot_count", name="镜头数量",
                status="pass" if shots == expected_shots else "warn",
                severity="warn",
                detail=f"时间线 {shots} 镜 / 预期 {expected_shots} 镜",
                metrics={"timeline_shots": shots, "expected": expected_shots},
            ))
        return summary

    # ------------------------------------------------------------------
    @staticmethod
    def _check_duration_target(actual_s: float, target_s: float) -> QCCheck:
        check = QCCheck(check_id="duration_target", name="配置时长",
                        metrics={"actual_s": actual_s, "target_s": target_s})
        tolerance = max(2.0, float(target_s) * 0.2)
        if not actual_s:
            check.status = "warn"
            check.detail = "无法读取成片时长"
        elif abs(actual_s - target_s) > tolerance:
            check.status = "warn"
            check.detail = (f"成片 {actual_s:.1f}s 偏离配置目标 {target_s:.1f}s"
                            f"（超过 ±{tolerance:.1f}s；可能由配音时长锁定导致）")
        else:
            check.status = "pass"
            check.detail = f"{actual_s:.1f}s（目标 {target_s:.1f}s）"
        return check

    # ------------------------------------------------------------------
    def check_provenance(self, provenance: dict | None,
                         timeline: Timeline | None) -> QCCheck:
        """校验生成资产与 BGM 的 provenance/license 是否可追溯。

        调用于每个任务一次（不是每语种一次），因为镜头与 BGM 由所有语种共享。
        """
        check = QCCheck(check_id="provenance", name="内容溯源与许可")
        if not provenance:
            check.status = "fail"
            check.severity = "blocking"
            check.detail = "缺少 provenance.json"
            return check

        problems: list[str] = []
        warnings: list[str] = []
        shots = provenance.get("shots") or []
        if not shots:
            problems.append("provenance 没有镜头记录")
        for index, shot in enumerate(shots, 1):
            if not shot.get("provider"):
                problems.append(f"镜头 {shot.get('shot_id') or index} 缺少 Provider")
            if not shot.get("source_type"):
                problems.append(f"镜头 {shot.get('shot_id') or index} 缺少 source_type")
            if not shot.get("license"):
                problems.append(f"镜头 {shot.get('shot_id') or index} 缺少 license")
        if timeline and shots and len(shots) != len(timeline.video_track):
            warnings.append(
                f"provenance 镜头数 {len(shots)} != 时间线 {len(timeline.video_track)}"
            )
        if not (provenance.get("ai_disclosure") or "").strip():
            warnings.append("缺少 AI 生成披露文本")

        bgm = provenance.get("bgm") or {}
        if timeline and timeline.bgm:
            if not bgm.get("source_type"):
                problems.append("BGM 缺少 source_type")
            license_text = str(bgm.get("license") or "").strip()
            if not license_text or license_text.lower() in {"unknown", "none", "n/a"}:
                problems.append("BGM 缺少有效 license")
            elif bgm.get("source_type") == "licensed" and not bgm.get("attribution"):
                warnings.append("第三方 BGM 缺少 attribution")
        elif not bgm:
            warnings.append("成片不含 BGM（已关闭或生成失败）")

        check.metrics = {
            "shot_count": len(shots),
            "bgm_source_type": bgm.get("source_type", ""),
            "bgm_license": bgm.get("license", ""),
        }
        if problems:
            check.status = "fail"
            check.severity = "blocking"
            check.detail = "；".join(problems)
        elif warnings:
            check.status = "warn"
            check.detail = "；".join(warnings)
        else:
            check.status = "pass"
            check.detail = (f"{len(shots)} 个生成镜头、BGM 许可 "
                            f"{bgm.get('license') or '无'} 均可追溯")
        return check

    # ------------------------------------------------------------------
    def _check_faststart(self, path: str) -> QCCheck:
        check = QCCheck(check_id="faststart", name="Faststart")
        try:
            with open(path, "rb") as f:
                head = f.read(65536)
            moov = head.find(b"moov")
            mdat = head.find(b"mdat")
            if moov >= 0 and (mdat < 0 or moov < mdat):
                check.status = "pass"
                check.detail = "moov 位于 mdat 之前"
            else:
                check.status = "warn"
                check.detail = "moov 不在文件头部，首帧加载可能较慢"
        except OSError as exc:
            check.status = "warn"
            check.detail = f"无法读取文件头: {exc}"
        return check

    def _check_dynamic(self, path: str, degraded_shots: list[str],
                       padded_shots: list[str] | None = None) -> QCCheck | None:
        padded_shots = padded_shots or []
        check = QCCheck(check_id="dynamic", name="动态/黑帧",
                        metrics={"degraded_shots": degraded_shots,
                                 "padded_shots": padded_shots})
        try:
            proc = run_ffmpeg([
                "-i", path, "-an", "-vf",
                "freezedetect=n=0.003:d=1.0,blackdetect=d=0.5:pix_th=0.10",
                "-f", "null", "-",
            ], timeout=self.ffmpeg_timeout, check=False)
            text = (proc.stderr or "") + (proc.stdout or "")
        except Exception as exc:
            check.status = "warn"
            check.detail = f"动态检测失败: {exc}"
            return check

        freezes = [float(x) for x in _FREEZE_RE.findall(text)]
        blacks = [float(x) for x in _BLACK_RE.findall(text)]
        check.metrics.update({
            "freeze_starts": freezes[:10], "freeze_count": len(freezes),
            "black_starts": blacks[:10], "black_count": len(blacks),
        })
        if blacks:
            check.status = "warn"
            check.detail = f"检测到 {len(blacks)} 处黑场"
        elif freezes:
            excused = sorted(set(degraded_shots) | set(padded_shots))
            if excused:
                check.status = "warn"
                check.detail = (f"检测到 {len(freezes)} 处静止；"
                                f"降级/补帧镜头 {', '.join(excused[:5])}")
            else:
                check.status = "fail"
                check.severity = "blocking"
                check.detail = f"检测到 {len(freezes)} 处 >1s 静止画面"
        else:
            check.status = "pass"
            check.detail = "未检测到长时间冻结或黑屏"
        return check

    def _check_loudness(self, path: str) -> QCCheck | None:
        check = QCCheck(check_id="loudness", name="响度")
        try:
            proc = run_ffmpeg([
                "-i", path, "-vn", "-af",
                "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=summary",
                "-f", "null", "-",
            ], timeout=self.ffmpeg_timeout, check=False)
            text = (proc.stderr or "") + (proc.stdout or "")
        except Exception as exc:
            check.status = "warn"
            check.detail = f"响度检测失败: {exc}"
            return check

        integrated = _LOUDNESS_RE.search(text)
        peak = _PEAK_RE.search(text)
        if not integrated:
            check.status = "warn"
            check.detail = "未能读取响度"
            return check
        lufs = float(integrated.group(1))
        true_peak = float(peak.group(1)) if peak else None
        check.metrics.update({"integrated_lufs": lufs, "true_peak_dbtp": true_peak})
        problems = []
        if abs(lufs + 16) > 3:
            problems.append(f"综合响度 {lufs:.1f} LUFS（目标 -16）")
        if true_peak is not None and true_peak > -1.0:
            problems.append(f"真峰值 {true_peak:.1f} dBTP 接近削波")
        if problems:
            check.status = "warn"
            check.detail = "；".join(problems)
        else:
            check.status = "pass"
            check.detail = f"{lufs:.1f} LUFS / TP {true_peak if true_peak is not None else 'n/a'} dBTP"
        return check

    def _check_av_sync(self, timeline: Timeline) -> QCCheck:
        check = QCCheck(check_id="av_sync", name="音画同步")
        voice = {v.shot_index: v.start_s for v in timeline.voice_track}
        deviations = []
        for entry in timeline.video_track:
            if entry.shot_index not in voice:
                continue
            delta = abs(voice[entry.shot_index] - entry.start_s)
            if delta > 0.10:
                deviations.append({
                    "shot": entry.shot_id, "delta_ms": round(delta * 1000, 1),
                })
        check.metrics = {"deviations": deviations[:10],
                         "max_delta_ms": max([d["delta_ms"] for d in deviations], default=0)}
        if deviations:
            check.status = "warn" if max(d["delta_ms"] for d in deviations) <= 200 else "fail"
            check.severity = "warn" if check.status == "warn" else "blocking"
            check.detail = f"{len(deviations)} 个镜头配音起点偏差 >100ms"
        else:
            check.status = "pass"
            check.detail = "逐镜配音起点与镜头起点一致"
        return check

    def _check_subtitles(self, timeline: Timeline) -> QCCheck:
        check = QCCheck(check_id="subtitles", name="字幕覆盖")
        cues = timeline.subtitle_track or []
        if not cues:
            check.status = "warn"
            check.detail = "时间线没有字幕 cue"
            return check
        covered = set()
        bad = 0
        for cue in cues:
            covered.add(cue.shot_index)
            entry = next((v for v in timeline.video_track
                          if v.shot_index == cue.shot_index), None)
            if entry and (cue.start_s < entry.start_s - 0.25
                          or cue.end_s > entry.start_s + entry.duration_s + 0.35):
                bad += 1
        missing = [v.shot_id for v in timeline.video_track
                   if v.shot_index not in covered]
        check.metrics = {"cues": len(cues), "missing_shots": missing,
                         "out_of_range": bad}
        if missing:
            check.status = "warn"
            check.detail = f"{len(missing)} 个镜头无字幕: {', '.join(missing[:5])}"
        elif bad:
            check.status = "warn"
            check.detail = f"{bad} 条字幕超出镜头区间"
        else:
            check.status = "pass"
            check.detail = f"{len(cues)} 条字幕覆盖全部镜头"
        return check


def load_timeline(job_dir: str, lang: str) -> Timeline | None:
    path = os.path.join(job_dir, "timeline", f"{lang}.timeline.json")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return Timeline.from_dict(json.load(f))
    except Exception:
        return None
