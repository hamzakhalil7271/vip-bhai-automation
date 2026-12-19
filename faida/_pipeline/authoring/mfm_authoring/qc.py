from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from .util import find_ffmpeg, now_iso, read_json, run_cmd, sha256_file, write_json_atomic

SRT_TIME = re.compile(r"(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})")


def _secs(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def parse_srt(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"ok": False, "error": "missing SRT", "cues": []}
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    blocks = re.split(r"\r?\n\r?\n", text.strip())
    cues: list[dict[str, Any]] = []
    errors: list[str] = []
    for bi, block in enumerate(blocks):
        lines = [x for x in block.splitlines() if x.strip()]
        if len(lines) < 3:
            continue
        idx = lines[0].strip()
        m = SRT_TIME.search("\n".join(lines))
        if not m:
            errors.append(f"cue {idx}: bad timing")
            continue
        start = _secs(*m.groups()[:4])
        end = _secs(*m.groups()[4:])
        body = " ".join(lines[2:]).strip()
        if end <= start:
            errors.append(f"cue {idx}: end <= start")
        if not body:
            errors.append(f"cue {idx}: empty text")
        if len(body) > 120:
            errors.append(f"cue {idx}: text too long ({len(body)} chars)")
        cues.append({"index": idx, "start": round(start, 3), "end": round(end, 3), "text": body, "chars": len(body)})
    for a, b in zip(cues, cues[1:]):
        if b["start"] < a["end"] - 0.01:
            errors.append(f"cue {b['index']}: overlaps cue {a['index']}")
    return {"ok": not errors and len(cues) > 0, "cues": cues, "errors": errors, "count": len(cues)}


def probe_video(ffprobe: str, path: Path) -> dict[str, Any]:
    res = run_cmd([ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)], timeout=60)
    if not res["ok"]:
        return {"ok": False, "error": res["stderr"], "raw": None}
    try:
        data = json.loads(res["stdout"])
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"bad ffprobe JSON: {exc}", "raw": res["stdout"][:500]}
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    audio = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    return {"ok": True, "raw": data, "video": video, "audio": audio, "format": data.get("format", {})}


def _fps(value: str | None) -> float:
    if not value or "/" not in value:
        return 0.0
    a, b = value.split("/", 1)
    try:
        return float(a) / float(b) if float(b) else 0.0
    except ValueError:
        return 0.0


def run_blackdetect(ffmpeg: str, path: Path) -> dict[str, Any]:
    res = run_cmd([ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-vf", "blackdetect=d=0.5:pix_th=0.10", "-an", "-f", "null", "-"], timeout=180)
    text = (res["stdout"] or "") + "\n" + (res["stderr"] or "")
    spans = []
    for m in re.finditer(r"black_start:([0-9.]+)\s+black_end:([0-9.]+)\s+black_duration:([0-9.]+)", text):
        spans.append({"start": float(m.group(1)), "end": float(m.group(2)), "duration": float(m.group(3))})
    longest = max([s["duration"] for s in spans], default=0.0)
    return {"ok": True, "spans": spans, "longest": longest, "text_tail": text[-800:] if not spans else ""}


def scan_decode_errors(ffmpeg: str, path: Path) -> dict[str, Any]:
    res = run_cmd([ffmpeg, "-v", "error", "-i", str(path), "-f", "null", "-"], timeout=240)
    err = (res["stderr"] or "").strip()
    return {"ok": res["code"] == 0 and not err, "code": res["code"], "error": err[-1200:]}


def make_contact_sheet(ffmpeg: str, path: Path, out: Path, duration: float) -> dict[str, Any]:
    out.parent.mkdir(parents=True, exist_ok=True)
    fps = max(1.0 / 6.0, 9.0 / max(duration, 1.0))
    vf = f"fps={fps:.5f},scale=360:640:force_original_aspect_ratio=decrease,pad=360:640:(ow-iw)/2:(oh-ih)/2:color=white,tile=3x3"
    res = run_cmd([ffmpeg, "-v", "error", "-y", "-i", str(path), "-vf", vf, "-frames:v", "1", "-q:v", "3", str(out)], timeout=180)
    return {"ok": res["ok"] and out.exists() and out.stat().st_size > 5000, "path": str(out), "error": res["stderr"][-500:]}


def qc_output(workspace: Path, output_dir: Path, write_report: bool = True, contact_sheet: bool = True) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []

    def add(name: str, ok: bool, detail: str = "", required: bool = True) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail, "required": required})
        if required and not ok:
            errors.append(f"{name}: {detail}")

    ffmpeg, ffprobe = find_ffmpeg(workspace)
    add("ffmpeg_available", bool(ffmpeg and ffprobe), str(ffmpeg or ""))
    manifest_path = output_dir / "manifest.json"
    manifest = None
    try:
        manifest = read_json(manifest_path, None)
    except ValueError as exc:
        add("manifest_json", False, str(exc))
    add("manifest_present", isinstance(manifest, dict), str(manifest_path))
    mp4 = None
    if isinstance(manifest, dict) and manifest.get("mp4"):
        mp4 = Path(str(manifest["mp4"]))
    if not mp4 or not mp4.exists():
        candidates = sorted(output_dir.glob("*.mp4"))
        mp4 = candidates[0] if candidates else None
    add("video_present", bool(mp4 and mp4.exists()), str(mp4 or "missing"))

    info = {"duration": 0.0, "width": 0, "height": 0, "fps": 0.0, "bytes": 0}
    if mp4 and mp4.exists() and ffprobe:
        info["bytes"] = mp4.stat().st_size
        probe = probe_video(ffprobe, mp4)
        add("probe_ok", probe["ok"], str(probe.get("error", "")))
        if probe["ok"]:
            v = probe.get("video") or {}
            a = probe.get("audio") or {}
            fmt = probe.get("format") or {}
            try:
                info["duration"] = float(fmt.get("duration") or 0)
            except (TypeError, ValueError):
                info["duration"] = 0
            info["width"] = int(v.get("width") or 0)
            info["height"] = int(v.get("height") or 0)
            info["fps"] = _fps(v.get("r_frame_rate"))
            add("duration_58_5_61_5", 58.5 <= info["duration"] <= 61.5, f"duration={info['duration']:.3f}s")
            add("resolution_1080x1920", info["width"] == 1080 and info["height"] == 1920, f"{info['width']}x{info['height']}")
            add("fps_30", 29.5 <= info["fps"] <= 30.5, f"fps={info['fps']:.3f}")
            add("audio_stream", bool(a), str(a.get("codec_name", "")))
            if a:
                add("audio_aac", str(a.get("codec_name", "")).lower() == "aac", str(a.get("codec_name")))
                add("audio_stereo", int(a.get("channels") or 0) == 2, f"channels={a.get('channels')}")
            add("video_codec_h264", str(v.get("codec_name", "")).lower() in {"h264", "avc1"}, str(v.get("codec_name")))
            add("file_size", info["bytes"] > 500_000, f"bytes={info['bytes']}")

        if manifest:
            declared = str(manifest.get("sha256") or "")
            actual = sha256_file(mp4)
            add("manifest_video_sha256", bool(declared) and declared == actual, f"declared={declared[:16]}... actual={actual[:16]}...")
            try:
                lufs = float(manifest.get("loudness_lufs"))
                peak = float(manifest.get("true_peak_dbfs"))
                add("loudness_minus14", abs(lufs - (-14.0)) <= 1.0, f"lufs={lufs}")
                add("true_peak_le_minus1", peak <= -1.0, f"peak={peak}")
            except (TypeError, ValueError):
                add("loudness_metadata", False, "manifest lacks numeric loudness/peak")
            add("manifest_checks_all_true", all(bool(v) for v in (manifest.get("checks") or {}).values()), str(manifest.get("checks")))

        if ffmpeg:
            black = run_blackdetect(ffmpeg, mp4)
            add("black_frames_under_1_5s", black["longest"] < 1.5, f"longest={black['longest']:.2f}s spans={len(black['spans'])}")
            if black["longest"] >= 0.5:
                warnings.append(f"black segment {black['longest']:.2f}s detected")
            decode = scan_decode_errors(ffmpeg, mp4)
            add("decode_clean", decode["ok"], (decode.get("error") or "clean")[:300])
            if contact_sheet:
                cs = make_contact_sheet(ffmpeg, mp4, output_dir / "contact-sheet.jpg", info["duration"])
                add("contact_sheet", cs["ok"], cs.get("error", ""), required=False)

    srt = Path(str(manifest.get("srt"))) if manifest and manifest.get("srt") else (output_dir / f"{output_dir.name}.srt")
    srt_info = parse_srt(srt)
    add("srt_present", srt.exists(), str(srt))
    add("srt_valid", srt_info.get("ok", False), f"cues={srt_info.get('count', 0)} errors={srt_info.get('errors', [])}")
    if srt_info.get("count", 0) < 8:
        warnings.append("SRT has fewer than 8 cues")

    cover = Path(str(manifest.get("cover"))) if manifest and manifest.get("cover") else (output_dir / f"{output_dir.name}-cover.jpg")
    add("cover_present", cover.exists(), str(cover))

    post = Path(str(manifest.get("post"))) if manifest and manifest.get("post") else (output_dir / f"{output_dir.name}-post.txt")
    add("post_present", post.exists(), str(post))

    report = {
        "schema": "mfm-qc-v1",
        "checked_at": now_iso(),
        "output_dir": str(output_dir),
        "video": str(mp4 or ""),
        "info": info,
        "checks": checks,
        "warnings": list(dict.fromkeys(warnings)),
        "errors": list(dict.fromkeys(errors)),
        "ok": not errors,
    }
    if write_report:
        rdir = workspace / "_reports" / "qc"
        rdir.mkdir(parents=True, exist_ok=True)
        stem = output_dir.name
        write_json_atomic(rdir / f"{stem}.json", report)
        md = _qc_markdown(report)
        (rdir / f"{stem}.md").write_text(md, encoding="utf-8", newline="\n")
        report["report_md"] = str(rdir / f"{stem}.md")
        report["report_json"] = str(rdir / f"{stem}.json")
    if not report["ok"]:
        qroot = workspace / "_quarantine"
        qroot.mkdir(parents=True, exist_ok=True)
        qdir = qroot / output_dir.name
        qdir.mkdir(parents=True, exist_ok=True)
        (qdir / "QUARANTINE.txt").write_text(
            "This video failed automatic QC. Originals were not deleted.\n"
            f"Output: {output_dir}\nErrors:\n- " + "\n- ".join(report["errors"]) + "\n",
            encoding="utf-8", newline="\n",
        )
        if manifest_path.exists():
            shutil.copy2(manifest_path, qdir / "manifest.json")
        report["quarantine"] = str(qdir)
    return report


def _qc_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# QC report - {Path(report['output_dir']).name}",
        "",
        f"- Result: **{'PASS' if report['ok'] else 'FAIL'}**",
        f"- Video: `{report['video']}`",
        f"- Duration: {report['info'].get('duration')} s",
        f"- Resolution: {report['info'].get('width')}x{report['info'].get('height')}",
        f"- FPS: {report['info'].get('fps')}",
        "",
        "| Check | Required | Result | Detail |",
        "|---|---|---|---|",
    ]
    for c in report["checks"]:
        lines.append(f"| {c['name']} | {'yes' if c['required'] else 'no'} | {'PASS' if c['ok'] else 'FAIL'} | {str(c['detail']).replace('|', '/')[:240]} |")
    if report["errors"]:
        lines += ["", "## Errors", ""] + [f"- {e}" for e in report["errors"]]
    if report["warnings"]:
        lines += ["", "## Warnings", ""] + [f"- {w}" for w in report["warnings"]]
    return "\n".join(lines) + "\n"
