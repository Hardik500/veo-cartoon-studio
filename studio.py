#!/usr/bin/env python3
"""
veo-cartoon-studio — CLI for creating AI-generated cartoon videos using Google Veo 3.

Commands:
  new <project>          Create a new project with template YAML
  add <project>          Add a clip to a project
  generate <project>     Generate pending clips (or a specific clip)
  merge <project>        Stitch clips into final video with dissolve transitions
  upload <project>       Upload project files to GCS
  status <project>       Show project status
  list                   List all projects

Usage:
  python studio.py new my-story
  python studio.py add my-story --prompt "..." --scene "opening"
  python studio.py generate my-story
  python studio.py generate my-story --clip 3 --force
  python studio.py merge my-story
  python studio.py upload my-story
  python studio.py status my-story
  python studio.py list
"""

import argparse
import logging
import os
import sys
import time
from typing import Any, Dict, List, Optional

import yaml

# ---------------------------------------------------------------------------
# Bootstrap: ensure we can find config.yaml
# ---------------------------------------------------------------------------

STUDIO_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(STUDIO_DIR, "config.yaml")
PROJECTS_ROOT = os.path.join(STUDIO_DIR, "projects")

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------

def setup_logging(verbose: bool = False) -> None:
    """Configure logging — INFO by default, DEBUG with --verbose."""
    level = logging.DEBUG if verbose else logging.INFO
    fmt = "%(asctime)s [%(levelname)s] %(name)s: %(message)s" if verbose else "%(asctime)s [%(levelname)s] %(message)s"
    logging.basicConfig(
        level=level,
        format=fmt,
        datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    # Quieten noisy libraries
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("google.auth").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

def load_config() -> Dict[str, Any]:
    """
    Load config.yaml.

    Returns:
        Config dict.

    Raises:
        SystemExit: If config.yaml not found.
    """
    if not os.path.isfile(CONFIG_PATH):
        print(
            f"ERROR: config.yaml not found at {CONFIG_PATH}\n"
            f"Copy the example and fill in your values:\n"
            f"  cp config.example.yaml config.yaml\n"
            f"  nano config.yaml",
            file=sys.stderr,
        )
        sys.exit(1)

    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}

    return config


def get_veo_client(config: Dict[str, Any]) -> Any:
    """
    Build and return a VeoClient from config.

    Args:
        config: Loaded config dict.

    Returns:
        Configured VeoClient instance.
    """
    from lib.auth import get_credentials
    from lib.veo import VeoClient

    google_cfg = config.get("google", {})
    veo_cfg = config.get("veo", {})

    sa_path = google_cfg.get("service_account_path")
    creds = get_credentials(service_account_path=sa_path)

    return VeoClient(
        credentials=creds,
        project_id=google_cfg.get("project_id", ""),
        location=google_cfg.get("location", "us-central1"),
        model_generate=veo_cfg.get("model_generate", "veo-3.0-generate-preview"),
        model_extend=veo_cfg.get("model_extend", "veo-3.1-generate-preview"),
        clip_delay_seconds=int(veo_cfg.get("clip_delay_seconds", 10)),
        max_retries=int(veo_cfg.get("max_retries", 2)),
        poll_max_wait=int(veo_cfg.get("poll_max_wait", 700)),
    )


def get_gcs_client(config: Dict[str, Any]) -> Any:
    """
    Build and return a GCSClient from config.

    Args:
        config: Loaded config dict.

    Returns:
        Configured GCSClient instance.
    """
    from lib.auth import get_credentials
    from lib.gcs import GCSClient

    google_cfg = config.get("google", {})
    gcs_cfg = config.get("gcs", {})

    sa_path = google_cfg.get("service_account_path")
    creds = get_credentials(service_account_path=sa_path)
    bucket = gcs_cfg.get("bucket", "")

    if not bucket:
        print("ERROR: gcs.bucket not set in config.yaml", file=sys.stderr)
        sys.exit(1)

    return GCSClient(
        credentials=creds,
        bucket_name=bucket,
        project_id=google_cfg.get("project_id"),
    )


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_new(args: argparse.Namespace) -> int:
    """Create a new project with template YAML."""
    from lib.project import ProjectManager, ProjectError

    pm = ProjectManager(PROJECTS_ROOT)
    try:
        project = pm.create(args.project)
        yaml_path = project.yaml_path
        print(f"✅ Created project '{args.project}'")
        print(f"   Directory: {project.project_dir}")
        print(f"   Edit your story: {yaml_path}")
        print(f"\nNext steps:")
        print(f"  1. Edit {yaml_path} — add clips with prompts")
        print(f"  2. python studio.py generate {args.project}")
        return 0
    except ProjectError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


def cmd_add(args: argparse.Namespace) -> int:
    """Add a clip to an existing project."""
    from lib.project import ProjectManager, ProjectError

    pm = ProjectManager(PROJECTS_ROOT)
    try:
        project = pm.load(args.project)
    except (FileNotFoundError, ProjectError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    try:
        clip = project.add_clip(
            prompt=args.prompt,
            scene=args.scene or "",
        )
        print(f"✅ Added clip #{clip['id']} (scene: {clip['scene']}) to project '{args.project}'")
        print(f"   Prompt: {args.prompt[:100]}{'...' if len(args.prompt) > 100 else ''}")
        print(f"   Total clips: {len(project.clips)}")
        return 0
    except ProjectError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


def cmd_generate(args: argparse.Namespace) -> int:
    """Generate clips for a project."""
    from lib.project import ProjectManager, ProjectError
    from lib.stitcher import extract_last_frame, check_ffmpeg

    # Check ffmpeg is available (needed for frame extraction)
    try:
        check_ffmpeg()
    except RuntimeError as exc:
        print(f"WARNING: {exc}", file=sys.stderr)
        print("Frame extraction disabled — all clips will use text-to-video.", file=sys.stderr)

    config = load_config()
    pm = ProjectManager(PROJECTS_ROOT)

    try:
        project = pm.load(args.project)
    except (FileNotFoundError, ProjectError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    clips = project.clips
    if not clips:
        print(f"ERROR: Project '{args.project}' has no clips. Add some with 'studio.py add'")
        return 1

    # Determine which clips to generate
    if args.clip:
        # Specific clip requested
        target_clip = project.get_clip(args.clip)
        if target_clip is None:
            print(f"ERROR: Clip #{args.clip} not found in project '{args.project}'")
            print(f"Available clip IDs: {[c['id'] for c in clips]}")
            return 1
        clips_to_process = [target_clip]
    else:
        # All pending/failed clips (skip generated unless --force)
        if args.force:
            clips_to_process = list(clips)
        else:
            clips_to_process = [
                c for c in clips
                if c.get("status") in ("pending", "failed")
            ]
            already_done = sum(1 for c in clips if c.get("status") == "generated")
            if already_done:
                logger.info("Skipping %d already-generated clips. Use --force to regenerate all.", already_done)

    if not clips_to_process:
        print(f"✅ All clips already generated for '{args.project}'!")
        print(f"   Run: python studio.py merge {args.project}")
        return 0

    print(f"Generating {len(clips_to_process)} clip(s) for project '{args.project}'...")

    # Build Veo client
    try:
        veo = get_veo_client(config)
    except Exception as exc:
        print(f"ERROR building Veo client: {exc}", file=sys.stderr)
        return 1

    project_config = project.config
    style = project_config.get("style", "")
    aspect_ratio = project_config.get("aspect_ratio", "16:9")
    duration = int(project_config.get("duration_seconds", 8))
    use_reference = not args.no_reference

    success_count = 0
    fail_count = 0

    for i, clip in enumerate(clips_to_process):
        clip_id = clip["id"]
        scene = clip.get("scene", f"clip_{clip_id}")
        prompt = clip.get("prompt", "")

        if not prompt:
            logger.warning("Clip #%d has empty prompt — skipping", clip_id)
            continue

        # Compose full prompt with style prefix
        full_prompt = f"{style} {prompt}".strip() if style else prompt

        print(f"\n[{i+1}/{len(clips_to_process)}] Generating clip #{clip_id} — {scene}")
        logger.info("Prompt: %s", full_prompt[:120])

        # Mark as generating
        project.update_clip_status(clip_id, "generating")

        # Determine clip index in full clip list (for previous-clip lookup)
        full_index = next((j for j, c in enumerate(project.clips) if c["id"] == clip_id), 0)

        # Try to use previous clip's last frame for character consistency
        reference_frame: Optional[str] = None
        if use_reference and full_index > 0:
            prev_clip = project.clips[full_index - 1]
            prev_file = prev_clip.get("file")
            if prev_file and os.path.isfile(prev_file):
                frame_out = project.frame_path(prev_clip["id"])
                try:
                    extract_last_frame(prev_file, frame_out)
                    reference_frame = frame_out
                    logger.info("Using reference frame from clip #%d: %s", prev_clip["id"], frame_out)
                except Exception as exc:
                    logger.warning("Could not extract reference frame: %s", exc)

        output_path = project.clip_path(clip_id)
        os.makedirs(project.clips_dir, exist_ok=True)

        # Attempt generation with retries
        generated = False
        last_error = ""

        for attempt in range(1, veo.max_retries + 2):
            try:
                logger.info("Attempt %d/%d for clip #%d", attempt, veo.max_retries + 1, clip_id)

                # Submit to Veo
                if reference_frame:
                    op_name = veo.submit_image_to_video(
                        prompt=full_prompt,
                        image_path=reference_frame,
                        aspect_ratio=aspect_ratio,
                        duration=duration,
                    )
                else:
                    op_name = veo.submit_text_to_video(
                        prompt=full_prompt,
                        aspect_ratio=aspect_ratio,
                        duration=duration,
                    )

                # Poll for completion
                result = veo.poll_operation(op_name)

                # Save clip
                if veo.save_clip(result, output_path):
                    project.update_clip_status(
                        clip_id, "generated",
                        file=output_path,
                        increment_attempts=True,
                    )
                    size_mb = os.path.getsize(output_path) / (1024 * 1024)
                    print(f"  ✅ Clip #{clip_id} generated ({size_mb:.1f} MB): {output_path}")
                    success_count += 1
                    generated = True
                    break
                else:
                    raise RuntimeError("save_clip() returned False — check logs")

            except (TimeoutError, RuntimeError, Exception) as exc:
                last_error = str(exc)
                logger.error("Attempt %d failed for clip #%d: %s", attempt, clip_id, exc)
                if attempt < veo.max_retries + 1:
                    wait = 30 * attempt
                    logger.info("Retrying in %ds...", wait)
                    time.sleep(wait)

        if not generated:
            project.update_clip_status(
                clip_id, "failed",
                error=last_error,
                increment_attempts=True,
            )
            print(f"  ❌ Clip #{clip_id} FAILED after {veo.max_retries + 1} attempts")
            logger.error("Last error: %s", last_error)
            fail_count += 1

        # Rate limit delay between clips (skip after last clip)
        if i < len(clips_to_process) - 1:
            delay = veo.clip_delay_seconds
            logger.info("Waiting %ds before next clip...", delay)
            time.sleep(delay)

    # Summary
    print(f"\n{'='*50}")
    print(f"Generation complete: {success_count} succeeded, {fail_count} failed")

    if fail_count == 0 and project.all_generated():
        print(f"\n✅ All clips ready! Merge them:")
        print(f"   python studio.py merge {args.project}")
    elif fail_count > 0:
        print(f"\n⚠️  Some clips failed. Retry with:")
        print(f"   python studio.py generate {args.project}")

    return 0 if fail_count == 0 else 1


def cmd_merge(args: argparse.Namespace) -> int:
    """Stitch all generated clips into a final video."""
    from lib.project import ProjectManager, ProjectError
    from lib.stitcher import stitch_clips, check_ffmpeg

    try:
        check_ffmpeg()
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    pm = ProjectManager(PROJECTS_ROOT)
    try:
        project = pm.load(args.project)
    except (FileNotFoundError, ProjectError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    generated = project.generated_clips()
    if not generated:
        print(f"ERROR: No generated clips found for '{args.project}'")
        print(f"Run: python studio.py generate {args.project}")
        return 1

    total = len(project.clips)
    done = len(generated)

    if done < total:
        pending_ids = [c["id"] for c in project.clips if c.get("status") != "generated"]
        print(f"⚠️  Only {done}/{total} clips are generated. Missing: {pending_ids}")
        if not args.partial:
            print("Use --partial to merge available clips anyway.")
            return 1

    clip_files = [c["file"] for c in generated if c.get("file") and os.path.isfile(c["file"])]

    if not clip_files:
        print("ERROR: No valid clip files found on disk.")
        return 1

    project_config = project.config
    resolution_str = project_config.get("resolution", "1280:720")
    try:
        w, h = [int(x) for x in resolution_str.split(":")]
    except ValueError:
        w, h = 1280, 720

    fade = float(project_config.get("fade_duration", 0.3))
    compress = args.compress

    output_path = project.output_path("final")
    if args.output:
        output_path = args.output

    os.makedirs(project.output_dir, exist_ok=True)

    print(f"Stitching {len(clip_files)} clips → {output_path}")
    print(f"  Resolution: {w}x{h}, Fade: {fade}s, Compress: {compress}")

    try:
        stitch_clips(
            clip_paths=clip_files,
            output_path=output_path,
            fade_duration=fade,
            resolution=(w, h),
            fps=24,
            compress_for_telegram=compress,
        )
        size_mb = os.path.getsize(output_path) / (1024 * 1024)
        print(f"\n✅ Final video saved ({size_mb:.1f} MB): {output_path}")
        return 0
    except Exception as exc:
        print(f"ERROR during stitching: {exc}", file=sys.stderr)
        logger.exception("Stitch error")
        return 1


def cmd_upload(args: argparse.Namespace) -> int:
    """Upload project files to GCS."""
    from lib.project import ProjectManager, ProjectError

    config = load_config()
    pm = ProjectManager(PROJECTS_ROOT)

    try:
        project = pm.load(args.project)
    except (FileNotFoundError, ProjectError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    try:
        gcs = get_gcs_client(config)
    except Exception as exc:
        print(f"ERROR building GCS client: {exc}", file=sys.stderr)
        return 1

    print(f"Uploading project '{args.project}' to GCS bucket '{gcs.bucket_name}'...")

    try:
        uploaded = gcs.upload_project(
            project_dir=project.project_dir,
            project_name=args.project,
            include_clips=not args.no_clips,
            include_output=not args.no_output,
        )
        print(f"\n✅ Uploaded {len(uploaded)} files:")
        for uri in uploaded:
            print(f"   {uri}")
        return 0
    except Exception as exc:
        print(f"ERROR during upload: {exc}", file=sys.stderr)
        logger.exception("Upload error")
        return 1


def cmd_status(args: argparse.Namespace) -> int:
    """Show project status."""
    from lib.project import ProjectManager, ProjectError

    pm = ProjectManager(PROJECTS_ROOT)
    try:
        project = pm.load(args.project)
    except (FileNotFoundError, ProjectError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    data = project.data
    cfg = project.config
    clips = project.clips

    print(f"\n{'='*60}")
    print(f"  Project: {data.get('name', args.project)}")
    print(f"  Created: {data.get('created', 'unknown')}")
    print(f"  Aspect:  {cfg.get('aspect_ratio', '?')}  |  Duration: {cfg.get('duration_seconds', '?')}s")
    print(f"  Clips:   {len(clips)} total")
    print(f"{'='*60}")

    if not clips:
        print("  (no clips defined)")
        return 0

    # Status icons
    icon = {"pending": "⏳", "generating": "🔄", "generated": "✅", "failed": "❌"}

    for clip in clips:
        cid = clip.get("id", "?")
        scene = clip.get("scene", "")
        status = clip.get("status", "unknown")
        attempts = clip.get("attempts", 0)
        file_path = clip.get("file")
        err = clip.get("last_error")

        size_str = ""
        if file_path and os.path.isfile(file_path):
            mb = os.path.getsize(file_path) / (1024 * 1024)
            size_str = f" ({mb:.1f}MB)"

        print(f"\n  {icon.get(status, '?')} Clip #{cid}: {scene}")
        print(f"     Status:   {status}  |  Attempts: {attempts}")
        if file_path:
            print(f"     File:     {os.path.basename(file_path)}{size_str}")
        if err:
            print(f"     Error:    {err[:120]}")
        prompt = clip.get("prompt", "")
        print(f"     Prompt:   {prompt[:100]}{'...' if len(prompt) > 100 else ''}")

    # Summary line
    done = sum(1 for c in clips if c.get("status") == "generated")
    pending = sum(1 for c in clips if c.get("status") == "pending")
    failed = sum(1 for c in clips if c.get("status") == "failed")
    generating = sum(1 for c in clips if c.get("status") == "generating")

    print(f"\n{'='*60}")
    print(f"  Summary: {done} generated | {pending} pending | {failed} failed | {generating} running")

    # Check output
    output_path = project.output_path("final")
    if os.path.isfile(output_path):
        mb = os.path.getsize(output_path) / (1024 * 1024)
        print(f"  Final:   {output_path} ({mb:.1f}MB)")

    print(f"{'='*60}\n")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    """List all projects."""
    from lib.project import ProjectManager

    pm = ProjectManager(PROJECTS_ROOT)
    projects = pm.list_projects()

    if not projects:
        print("No projects found.")
        print(f"Create one with: python studio.py new <project-name>")
        return 0

    print(f"\n{'='*60}")
    print(f"  Projects in {PROJECTS_ROOT}")
    print(f"{'='*60}")

    for p in projects:
        total = p.get("total", 0)
        done = p.get("generated", 0)
        failed = p.get("failed", 0)
        created = p.get("created", "")[:10]

        status_bar = f"{done}/{total}"
        flags = []
        if failed:
            flags.append(f"⚠️ {failed} failed")

        print(f"\n  📁 {p['slug']}")
        print(f"     Name:    {p.get('name', p['slug'])}")
        print(f"     Created: {created}")
        print(f"     Clips:   {status_bar} generated{'  ' + ', '.join(flags) if flags else ''}")

    print(f"\n{'='*60}\n")
    return 0


# ---------------------------------------------------------------------------
# CLI argument parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    """Build the argparse CLI."""
    parser = argparse.ArgumentParser(
        prog="studio.py",
        description="veo-cartoon-studio — AI cartoon video creator using Google Veo 3",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable debug logging")

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")
    subparsers.required = True

    # --- new ---
    p_new = subparsers.add_parser("new", help="Create a new project")
    p_new.add_argument("project", help="Project name (slug: letters, numbers, hyphens)")
    p_new.set_defaults(func=cmd_new)

    # --- add ---
    p_add = subparsers.add_parser("add", help="Add a clip to a project")
    p_add.add_argument("project", help="Project name")
    p_add.add_argument("--prompt", required=True, help="Video generation prompt")
    p_add.add_argument("--scene", default="", help="Scene identifier (optional label)")
    p_add.set_defaults(func=cmd_add)

    # --- generate ---
    p_gen = subparsers.add_parser("generate", help="Generate clips")
    p_gen.add_argument("project", help="Project name")
    p_gen.add_argument("--clip", type=int, default=None, metavar="ID", help="Generate/regenerate a specific clip by ID")
    p_gen.add_argument("--force", action="store_true", help="Regenerate all clips, including already-generated ones")
    p_gen.add_argument("--no-reference", action="store_true", dest="no_reference",
                       help="Disable image-to-video reference from previous clip")
    p_gen.set_defaults(func=cmd_generate)

    # --- merge ---
    p_merge = subparsers.add_parser("merge", help="Stitch clips into final video")
    p_merge.add_argument("project", help="Project name")
    p_merge.add_argument("--partial", action="store_true", help="Merge even if some clips are missing")
    p_merge.add_argument("--compress", action="store_true", help="Compress output for Telegram (<16MB)")
    p_merge.add_argument("--output", default=None, help="Custom output file path")
    p_merge.set_defaults(func=cmd_merge)

    # --- upload ---
    p_upload = subparsers.add_parser("upload", help="Upload project files to GCS")
    p_upload.add_argument("project", help="Project name")
    p_upload.add_argument("--no-clips", action="store_true", help="Skip individual clip files")
    p_upload.add_argument("--no-output", action="store_true", help="Skip final output files")
    p_upload.set_defaults(func=cmd_upload)

    # --- status ---
    p_status = subparsers.add_parser("status", help="Show project clip status")
    p_status.add_argument("project", help="Project name")
    p_status.set_defaults(func=cmd_status)

    # --- list ---
    p_list = subparsers.add_parser("list", help="List all projects")
    p_list.set_defaults(func=cmd_list)

    return parser


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> int:
    """Main CLI entry point."""
    parser = build_parser()
    args = parser.parse_args()
    setup_logging(verbose=args.verbose)

    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("\n\nInterrupted by user.", file=sys.stderr)
        return 130
    except Exception as exc:
        logger.exception("Unexpected error")
        print(f"\nFATAL ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
