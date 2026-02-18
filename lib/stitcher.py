"""
Video stitcher — merges clips into a final video with xfade dissolve transitions.

Key features:
- Preserves audio alongside video xfade transitions
- Consistent format normalization before stitching (fps=24, resolution)
- Telegram-friendly compression option (<16MB)
- Extracts last frame from a clip (for character consistency)
- Uses ffmpeg for all video operations
"""

import logging
import os
import subprocess
import tempfile
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)


def _run_ffmpeg(args: List[str], desc: str = "") -> subprocess.CompletedProcess:
    """
    Run an ffmpeg command, logging the call.

    Args:
        args: ffmpeg argument list (without 'ffmpeg' prefix).
        desc: Human-readable description for logging.

    Returns:
        CompletedProcess result.

    Raises:
        RuntimeError: If ffmpeg exits with non-zero code.
    """
    cmd = ["ffmpeg", "-y"] + args
    logger.debug("ffmpeg %s: %s", desc, " ".join(cmd))
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        logger.error("ffmpeg failed (%s):\n%s", desc, result.stderr[-3000:])
        raise RuntimeError(f"ffmpeg failed during '{desc}': {result.stderr[-1000:]}")
    return result


def check_ffmpeg() -> None:
    """
    Verify ffmpeg is installed and accessible.

    Raises:
        RuntimeError: If ffmpeg is not found in PATH.
    """
    try:
        result = subprocess.run(
            ["ffmpeg", "-version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode != 0:
            raise RuntimeError("ffmpeg returned non-zero exit code")
        logger.debug("ffmpeg found: %s", result.stdout.split("\n")[0])
    except FileNotFoundError:
        raise RuntimeError(
            "ffmpeg not found. Install it:\n"
            "  Ubuntu/Debian: sudo apt install ffmpeg\n"
            "  macOS: brew install ffmpeg\n"
            "  Windows: https://ffmpeg.org/download.html"
        )


def get_video_info(video_path: str) -> dict:
    """
    Get video metadata using ffprobe.

    Args:
        video_path: Path to video file.

    Returns:
        Dict with keys: width, height, fps, duration, has_audio.
    """
    if not os.path.isfile(video_path):
        raise FileNotFoundError(f"Video not found: {video_path}")

    cmd = [
        "ffprobe", "-v", "quiet", "-print_format", "json",
        "-show_streams", "-show_format", video_path,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {video_path}: {result.stderr}")

    import json
    info = json.loads(result.stdout)

    streams = info.get("streams", [])
    fmt = info.get("format", {})

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    width = height = fps = 0
    duration = float(fmt.get("duration", 0))

    if video_stream:
        width = int(video_stream.get("width", 0))
        height = int(video_stream.get("height", 0))
        r_frame_rate = video_stream.get("r_frame_rate", "24/1")
        try:
            num, den = r_frame_rate.split("/")
            fps = float(num) / float(den) if float(den) else 24.0
        except Exception:
            fps = 24.0
        if not duration:
            duration = float(video_stream.get("duration", 0))

    return {
        "width": width,
        "height": height,
        "fps": round(fps, 2),
        "duration": duration,
        "has_audio": audio_stream is not None,
    }


def extract_last_frame(video_path: str, output_path: str) -> str:
    """
    Extract the last frame from a video as a PNG image.

    Used to feed into image-to-video for character consistency.

    Args:
        video_path: Path to source video.
        output_path: Path to write the PNG frame.

    Returns:
        output_path on success.

    Raises:
        RuntimeError: If extraction fails.
    """
    if not os.path.isfile(video_path):
        raise FileNotFoundError(f"Video not found: {video_path}")

    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    # Get total duration first
    info = get_video_info(video_path)
    duration = info.get("duration", 0)

    if duration > 0:
        # Seek to ~0.5s before end for a good representative frame
        seek_time = max(0, duration - 0.5)
        _run_ffmpeg([
            "-ss", str(seek_time),
            "-i", video_path,
            "-vframes", "1",
            "-q:v", "2",
            output_path,
        ], desc="extract_last_frame")
    else:
        # Fallback: use sseof to get last frame
        _run_ffmpeg([
            "-sseof", "-0.5",
            "-i", video_path,
            "-vframes", "1",
            "-q:v", "2",
            output_path,
        ], desc="extract_last_frame_sseof")

    if not os.path.isfile(output_path):
        raise RuntimeError(f"Frame extraction produced no output at {output_path}")

    logger.info("Extracted last frame: %s", output_path)
    return output_path


def normalize_clip(
    input_path: str,
    output_path: str,
    width: int = 1280,
    height: int = 720,
    fps: int = 24,
) -> str:
    """
    Re-encode a clip to consistent format for seamless stitching.

    Normalizes: fps, resolution, codec (H.264 video + AAC audio).
    Adds silent audio track if clip has no audio.

    Args:
        input_path: Source clip path.
        output_path: Normalized output path.
        width: Target width in pixels.
        height: Target height in pixels.
        fps: Target frame rate.

    Returns:
        output_path on success.
    """
    info = get_video_info(input_path)
    has_audio = info.get("has_audio", False)

    if has_audio:
        audio_args = ["-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2"]
    else:
        # Generate silent audio so all clips have the same stream count
        audio_args = [
            "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-c:a", "aac", "-b:a", "128k", "-shortest",
        ]

    scale_filter = f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1"
    vf = f"{scale_filter},fps={fps}"

    if has_audio:
        _run_ffmpeg([
            "-i", input_path,
            "-vf", vf,
            "-c:v", "libx264", "-preset", "fast", "-crf", "18",
            *audio_args,
            "-movflags", "+faststart",
            output_path,
        ], desc=f"normalize {os.path.basename(input_path)}")
    else:
        _run_ffmpeg([
            "-i", input_path,
            "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-vf", vf,
            "-c:v", "libx264", "-preset", "fast", "-crf", "18",
            "-c:a", "aac", "-b:a", "128k",
            "-shortest",
            "-movflags", "+faststart",
            output_path,
        ], desc=f"normalize+audio {os.path.basename(input_path)}")

    logger.info("Normalized: %s", output_path)
    return output_path


def stitch_clips(
    clip_paths: List[str],
    output_path: str,
    fade_duration: float = 0.3,
    resolution: Tuple[int, int] = (1280, 720),
    fps: int = 24,
    compress_for_telegram: bool = False,
) -> str:
    """
    Stitch multiple video clips into one with xfade dissolve transitions.

    Audio streams are concatenated in sync with video xfade transitions.

    Args:
        clip_paths: Ordered list of clip file paths.
        output_path: Final output video path.
        fade_duration: Duration of dissolve transition in seconds.
        resolution: Output resolution as (width, height).
        fps: Output frame rate.
        compress_for_telegram: If True, compress to <16MB for Telegram.

    Returns:
        output_path on success.

    Raises:
        ValueError: If fewer than 1 clip provided.
        RuntimeError: If ffmpeg stitching fails.
    """
    if not clip_paths:
        raise ValueError("At least one clip is required for stitching")

    # Validate all clip files exist
    for p in clip_paths:
        if not os.path.isfile(p):
            raise FileNotFoundError(f"Clip not found: {p}")

    width, height = resolution
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    # Single clip — just normalize
    if len(clip_paths) == 1:
        logger.info("Single clip — normalizing only (no transitions needed)")
        normalize_clip(clip_paths[0], output_path, width, height, fps)
        return output_path

    with tempfile.TemporaryDirectory(prefix="veo-stitch-") as tmpdir:
        # Step 1: Normalize all clips to consistent format
        normalized: List[str] = []
        for i, clip_path in enumerate(clip_paths):
            norm_path = os.path.join(tmpdir, f"norm_{i:03d}.mp4")
            normalize_clip(clip_path, norm_path, width, height, fps)
            normalized.append(norm_path)

        # Step 2: Get durations for offset calculation
        durations: List[float] = []
        for p in normalized:
            info = get_video_info(p)
            durations.append(info["duration"])

        logger.info("Clip durations: %s", [f"{d:.2f}s" for d in durations])

        # Step 3: Build complex filtergraph with xfade + acrossfade
        # Each transition starts at: sum(durations[0..i]) - i*fade_duration
        n = len(normalized)

        # Build input args
        input_args: List[str] = []
        for p in normalized:
            input_args += ["-i", p]

        # Build xfade chain for video
        # xfade requires pairs: [v0][v1] -> xfade -> [vx01]
        # Then [vx01][v2] -> xfade -> [vx012] etc.
        video_filter_parts: List[str] = []
        audio_filter_parts: List[str] = []

        # Compute offset for each xfade
        # offset_i = sum(d[0]...d[i-1]) - i * fade_dur
        offsets: List[float] = []
        cumulative = 0.0
        for i in range(n - 1):
            cumulative += durations[i]
            offset = max(0.0, cumulative - (i + 1) * fade_duration)
            offsets.append(offset)
            cumulative -= fade_duration  # next clip starts earlier due to overlap

        # Video xfade chain
        prev_v = "[0:v]"
        for i in range(n - 1):
            next_v = f"[{i+1}:v]"
            out_v = f"[vx{i}]" if i < n - 2 else "[vout]"
            part = (
                f"{prev_v}{next_v}xfade=transition=dissolve:"
                f"duration={fade_duration}:offset={offsets[i]:.3f}{out_v}"
            )
            video_filter_parts.append(part)
            prev_v = f"[vx{i}]"

        # Audio acrossfade chain
        prev_a = "[0:a]"
        for i in range(n - 1):
            next_a = f"[{i+1}:a]"
            out_a = f"[ax{i}]" if i < n - 2 else "[aout]"
            part = (
                f"{prev_a}{next_a}acrossfade=d={fade_duration}:c1=tri:c2=tri{out_a}"
            )
            audio_filter_parts.append(part)
            prev_a = f"[ax{i}]"

        filtergraph = "; ".join(video_filter_parts + audio_filter_parts)

        # Step 4: Run stitching
        logger.info("Stitching %d clips with %.1fs dissolve transitions...", n, fade_duration)

        stitch_out = os.path.join(tmpdir, "stitched.mp4")
        _run_ffmpeg(
            input_args + [
                "-filter_complex", filtergraph,
                "-map", "[vout]",
                "-map", "[aout]",
                "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart",
                stitch_out,
            ],
            desc="stitch_xfade",
        )

        # Step 5: Optional Telegram compression (<16MB)
        if compress_for_telegram:
            final_out = os.path.join(tmpdir, "compressed.mp4")
            _compress_for_telegram(stitch_out, final_out)
            import shutil
            shutil.copy2(final_out, output_path)
        else:
            import shutil
            shutil.copy2(stitch_out, output_path)

    size_mb = os.path.getsize(output_path) / (1024 * 1024)
    logger.info("Final video saved (%.1f MB): %s", size_mb, output_path)
    return output_path


def _compress_for_telegram(input_path: str, output_path: str, target_mb: float = 15.0) -> str:
    """
    Compress a video to fit within Telegram's 16MB limit.

    Calculates required bitrate based on duration, targeting target_mb.

    Args:
        input_path: Source video path.
        output_path: Compressed output path.
        target_mb: Target file size in MB (default 15MB, leaving 1MB margin).

    Returns:
        output_path on success.
    """
    info = get_video_info(input_path)
    duration = info["duration"]

    if duration <= 0:
        logger.warning("Could not determine duration for compression — using defaults")
        duration = 60.0

    # Target bitrate in kbps: (target_bytes * 8) / duration / 1000
    target_bytes = target_mb * 1024 * 1024
    total_kbps = int((target_bytes * 8) / duration / 1000)
    audio_kbps = 96
    video_kbps = max(200, total_kbps - audio_kbps)

    logger.info(
        "Compressing for Telegram: duration=%.1fs, target=%.0fMB, video=%dkbps",
        duration, target_mb, video_kbps,
    )

    _run_ffmpeg([
        "-i", input_path,
        "-c:v", "libx264", "-b:v", f"{video_kbps}k", "-preset", "slow",
        "-c:a", "aac", "-b:a", f"{audio_kbps}k",
        "-movflags", "+faststart",
        output_path,
    ], desc="compress_telegram")

    final_mb = os.path.getsize(output_path) / (1024 * 1024)
    logger.info("Compressed: %.1f MB → %s", final_mb, output_path)
    return output_path
