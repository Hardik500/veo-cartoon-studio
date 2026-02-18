"""
Project manager — handles creation, loading, saving, and state tracking of projects.

A "project" is a directory under projects/<name>/ containing:
  - project.yaml  : clip definitions, config, and state
  - clips/        : generated .mp4 clips (clip_001.mp4, etc.)
  - frames/       : extracted reference frames (frame_001.png)
  - output/       : final merged videos

Project state machine per clip:
  pending → generating → generated
                      ↘→ failed → pending (on retry)
"""

import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import yaml

logger = logging.getLogger(__name__)

# Default project template config
DEFAULT_CONFIG: Dict[str, Any] = {
    "style": (
        "Colorful children's cartoon animation style, bright saturated colors, "
        "smooth animation, expressive characters, Studio Ghibli inspired, "
        "soft lighting, warm color palette."
    ),
    "aspect_ratio": "16:9",
    "duration_seconds": 8,
    "resolution": "1280:720",
    "fade_duration": 0.3,
}

VALID_STATUSES = frozenset({"pending", "generating", "generated", "failed"})
VALID_ASPECT_RATIOS = frozenset({"16:9", "9:16"})


class ProjectError(Exception):
    """Raised for project configuration or state errors."""
    pass


class Project:
    """
    Represents a veo-cartoon-studio project.

    Attributes:
        name: Project name (slug, used as directory name).
        project_dir: Absolute path to the project directory.
        data: Full project YAML data dict.
    """

    def __init__(self, name: str, projects_root: str) -> None:
        self.name = name
        self.projects_root = projects_root
        self.project_dir = os.path.join(projects_root, name)
        self.yaml_path = os.path.join(self.project_dir, "project.yaml")
        self.data: Dict[str, Any] = {}

    # ------------------------------------------------------------------
    # Directory helpers
    # ------------------------------------------------------------------

    @property
    def clips_dir(self) -> str:
        return os.path.join(self.project_dir, "clips")

    @property
    def frames_dir(self) -> str:
        return os.path.join(self.project_dir, "frames")

    @property
    def output_dir(self) -> str:
        return os.path.join(self.project_dir, "output")

    def clip_path(self, clip_id: int) -> str:
        """Return expected file path for a given clip ID."""
        return os.path.join(self.clips_dir, f"clip_{clip_id:03d}.mp4")

    def frame_path(self, clip_id: int) -> str:
        """Return expected frame path for a given clip ID."""
        return os.path.join(self.frames_dir, f"frame_{clip_id:03d}.png")

    def output_path(self, suffix: str = "final") -> str:
        """Return output video path."""
        return os.path.join(self.output_dir, f"{self.name}_{suffix}.mp4")

    # ------------------------------------------------------------------
    # YAML I/O
    # ------------------------------------------------------------------

    def save(self) -> None:
        """
        Persist project.yaml to disk.

        Writes atomically using a temp file + rename.
        """
        tmp_path = self.yaml_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            yaml.dump(self.data, f, allow_unicode=True, sort_keys=False, default_flow_style=False)
        os.replace(tmp_path, self.yaml_path)
        logger.debug("Saved project.yaml: %s", self.yaml_path)

    def load(self) -> "Project":
        """
        Load project.yaml from disk.

        Returns:
            Self (for chaining).

        Raises:
            FileNotFoundError: If project.yaml doesn't exist.
            ProjectError: If YAML is malformed.
        """
        if not os.path.isfile(self.yaml_path):
            raise FileNotFoundError(
                f"Project not found: {self.name}\n"
                f"Expected: {self.yaml_path}\n"
                f"Run: python studio.py new {self.name}"
            )
        try:
            with open(self.yaml_path, "r", encoding="utf-8") as f:
                self.data = yaml.safe_load(f) or {}
        except yaml.YAMLError as exc:
            raise ProjectError(f"Invalid project.yaml for '{self.name}': {exc}")

        self._validate()
        return self

    def _validate(self) -> None:
        """Validate loaded project data for required fields."""
        if "name" not in self.data:
            raise ProjectError(f"project.yaml missing 'name' field")
        if "clips" not in self.data:
            self.data["clips"] = []
        if "config" not in self.data:
            self.data["config"] = dict(DEFAULT_CONFIG)

        config = self.data["config"]
        aspect = config.get("aspect_ratio", "16:9")
        if aspect not in VALID_ASPECT_RATIOS:
            raise ProjectError(f"Invalid aspect_ratio '{aspect}' — use '16:9' or '9:16'")

    # ------------------------------------------------------------------
    # Clip accessors
    # ------------------------------------------------------------------

    @property
    def clips(self) -> List[Dict[str, Any]]:
        """Return the clips list from project data."""
        return self.data.get("clips", [])

    @property
    def config(self) -> Dict[str, Any]:
        """Return the project config dict."""
        return self.data.get("config", {})

    def get_clip(self, clip_id: int) -> Optional[Dict[str, Any]]:
        """Find a clip by its ID."""
        for clip in self.clips:
            if clip.get("id") == clip_id:
                return clip
        return None

    def get_clip_by_index(self, index: int) -> Optional[Dict[str, Any]]:
        """Get clip by 0-based list index."""
        clips = self.clips
        if 0 <= index < len(clips):
            return clips[index]
        return None

    def update_clip_status(
        self,
        clip_id: int,
        status: str,
        file: Optional[str] = None,
        error: Optional[str] = None,
        increment_attempts: bool = False,
    ) -> None:
        """
        Update a clip's status and optional metadata, then save project.

        Args:
            clip_id: The clip's ID.
            status: New status ('pending', 'generating', 'generated', 'failed').
            file: Path to generated file (set on success, cleared on retry).
            error: Error message (set on failure, cleared on success).
            increment_attempts: Whether to increment the attempts counter.
        """
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid status '{status}' — must be one of {VALID_STATUSES}")

        clip = self.get_clip(clip_id)
        if clip is None:
            raise ProjectError(f"Clip ID {clip_id} not found in project '{self.name}'")

        clip["status"] = status

        if file is not None:
            clip["file"] = file
        if status == "generated":
            clip["last_error"] = None  # Clear error on success
        if error is not None:
            clip["last_error"] = error
        if status == "pending" and file is None:
            clip["file"] = None  # Reset file path on re-queue
        if increment_attempts:
            clip["attempts"] = clip.get("attempts", 0) + 1

        self.save()

    def pending_clips(self) -> List[Dict[str, Any]]:
        """Return clips with status 'pending' or 'failed'."""
        return [c for c in self.clips if c.get("status") in ("pending", "failed")]

    def generated_clips(self) -> List[Dict[str, Any]]:
        """Return clips with status 'generated' and existing files."""
        result = []
        for c in self.clips:
            if c.get("status") == "generated":
                f = c.get("file")
                if f and os.path.isfile(f):
                    result.append(c)
        return result

    def all_generated(self) -> bool:
        """Return True if every clip has status 'generated'."""
        return all(c.get("status") == "generated" for c in self.clips) and len(self.clips) > 0

    def next_clip_id(self) -> int:
        """Return the next available clip ID (max + 1, or 1 if empty)."""
        if not self.clips:
            return 1
        return max(c.get("id", 0) for c in self.clips) + 1

    def add_clip(
        self,
        prompt: str,
        scene: str = "",
        clip_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Add a new clip entry to the project.

        Args:
            prompt: The video generation prompt.
            scene: Optional scene identifier (slug-style label).
            clip_id: Explicit ID (auto-assigned if None).

        Returns:
            The newly created clip dict.
        """
        if clip_id is None:
            clip_id = self.next_clip_id()

        # Validate no duplicate ID
        if self.get_clip(clip_id) is not None:
            raise ProjectError(f"Clip ID {clip_id} already exists in project '{self.name}'")

        clip: Dict[str, Any] = {
            "id": clip_id,
            "scene": scene or f"scene_{clip_id:03d}",
            "prompt": prompt,
            "status": "pending",
            "file": None,
            "attempts": 0,
            "last_error": None,
        }
        self.data.setdefault("clips", []).append(clip)
        self.save()
        logger.info("Added clip #%d ('%s') to project '%s'", clip_id, clip["scene"], self.name)
        return clip


class ProjectManager:
    """
    Manages all projects under a shared projects/ root directory.

    Args:
        projects_root: Path to the projects/ directory.
    """

    def __init__(self, projects_root: str) -> None:
        self.projects_root = os.path.abspath(projects_root)
        os.makedirs(self.projects_root, exist_ok=True)

    def _validate_name(self, name: str) -> None:
        """Ensure project name is a valid slug."""
        if not name:
            raise ProjectError("Project name cannot be empty")
        if not re.match(r"^[a-zA-Z0-9_-]+$", name):
            raise ProjectError(
                f"Invalid project name '{name}'\n"
                "Use only letters, numbers, hyphens, and underscores."
            )

    def create(self, name: str) -> Project:
        """
        Create a new project with template project.yaml.

        Args:
            name: Project name (slug).

        Returns:
            Newly created Project.

        Raises:
            ProjectError: If project already exists or name is invalid.
        """
        self._validate_name(name)

        project = Project(name, self.projects_root)

        if os.path.exists(project.project_dir):
            raise ProjectError(
                f"Project '{name}' already exists at {project.project_dir}\n"
                f"Use 'python studio.py status {name}' to inspect it."
            )

        # Create directory structure
        for d in [project.clips_dir, project.frames_dir, project.output_dir]:
            os.makedirs(d, exist_ok=True)
        logger.info("Created project directories: %s", project.project_dir)

        # Write template project.yaml
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        project.data = {
            "name": name,
            "created": now,
            "config": dict(DEFAULT_CONFIG),
            "clips": [
                {
                    "id": 1,
                    "scene": "opening",
                    "prompt": "Add your scene description here. Be vivid and specific.",
                    "status": "pending",
                    "file": None,
                    "attempts": 0,
                    "last_error": None,
                }
            ],
        }
        project.save()
        logger.info("Created project '%s'", name)
        return project

    def load(self, name: str) -> Project:
        """
        Load an existing project by name.

        Args:
            name: Project name.

        Returns:
            Loaded Project instance.
        """
        project = Project(name, self.projects_root)
        return project.load()

    def list_projects(self) -> List[Dict[str, Any]]:
        """
        List all projects in the projects root.

        Returns:
            List of dicts with project info (name, clip_count, status summary).
        """
        results = []
        if not os.path.isdir(self.projects_root):
            return results

        for entry in sorted(os.listdir(self.projects_root)):
            project_dir = os.path.join(self.projects_root, entry)
            yaml_path = os.path.join(project_dir, "project.yaml")
            if not os.path.isfile(yaml_path):
                continue
            try:
                project = Project(entry, self.projects_root).load()
                clips = project.clips
                total = len(clips)
                done = sum(1 for c in clips if c.get("status") == "generated")
                pending = sum(1 for c in clips if c.get("status") == "pending")
                failed = sum(1 for c in clips if c.get("status") == "failed")
                results.append({
                    "name": project.data.get("name", entry),
                    "slug": entry,
                    "created": project.data.get("created", ""),
                    "total": total,
                    "generated": done,
                    "pending": pending,
                    "failed": failed,
                })
            except Exception as exc:
                logger.warning("Could not load project '%s': %s", entry, exc)
                results.append({
                    "name": entry,
                    "slug": entry,
                    "created": "",
                    "total": 0,
                    "generated": 0,
                    "pending": 0,
                    "failed": 0,
                    "error": str(exc),
                })

        return results

    def exists(self, name: str) -> bool:
        """Return True if a project with this name exists."""
        return os.path.isfile(os.path.join(self.projects_root, name, "project.yaml"))
