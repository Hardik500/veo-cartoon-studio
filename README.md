# 🎬 veo-cartoon-studio

> AI-generated cartoon videos using Google Veo 3 — define your story as YAML, generate clips, merge into a final film.

[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

---

## What It Does

`veo-cartoon-studio` is a CLI tool that turns a YAML story file into a fully rendered cartoon video:

1. **Define** your story as a YAML file with per-scene prompts
2. **Generate** clips via Google Veo 3 (with character consistency frame-passing)
3. **Merge** all clips into a final video with smooth dissolve transitions
4. **Upload** to Google Cloud Storage for sharing or archiving

---

## Prerequisites

| Requirement | Notes |
|---|---|
| Python 3.10+ | `python3 --version` |
| [ffmpeg](https://ffmpeg.org/) | For stitching and frame extraction |
| Google Cloud SA key | Service account with `aiplatform.user` + `storage.admin` roles |
| GCP project with Veo API | Vertex AI API enabled, Veo 3 access approved |

### ffmpeg Installation

```bash
# Ubuntu/Debian
sudo apt install ffmpeg

# macOS
brew install ffmpeg

# Windows
# Download from https://ffmpeg.org/download.html and add to PATH
```

---

## Installation

```bash
# Clone
git clone https://github.com/Hardik500/veo-cartoon-studio.git
cd veo-cartoon-studio

# Create virtual environment
python3 -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

---

## Configuration

```bash
# Copy the example config
cp config.example.yaml config.yaml

# Edit with your values
nano config.yaml
```

**config.yaml** (never commit this — it's gitignored):

```yaml
google:
  service_account_path: "/path/to/your/service-account.json"
  project_id: "your-gcp-project-id"
  location: "us-central1"

gcs:
  bucket: "your-bucket-name"

veo:
  model_generate: "veo-3.0-generate-preview"
  model_extend: "veo-3.1-generate-preview"
  clip_delay_seconds: 10    # Seconds between clip submissions (rate limit protection)
  max_retries: 2            # Retry attempts per clip on failure
  poll_max_wait: 700        # Max seconds to wait for a clip to generate (~10-15 min)
```

### Google Cloud Setup

1. Create a service account in your GCP project
2. Grant roles: `Vertex AI User`, `Storage Admin`
3. Download the JSON key → set path in `config.yaml`
4. Enable the Vertex AI API
5. Request Veo 3 access via the [Vertex AI Model Garden](https://console.cloud.google.com/vertex-ai/model-garden)

---

## Usage

### Create a New Project

```bash
python studio.py new my-cartoon
```

Creates `projects/my-cartoon/` with a template `project.yaml`. Edit it to define your story.

---

### Add Clips via CLI

```bash
python studio.py add my-cartoon \
  --prompt "A brave hero enters a dark cave, torch flickering" \
  --scene "cave_entrance"

python studio.py add my-cartoon \
  --prompt "The hero discovers a glowing treasure chest deep inside the cave" \
  --scene "treasure_discovery"
```

---

### Generate Clips

```bash
# Generate all pending clips
python studio.py generate my-cartoon

# Generate a specific clip (by ID)
python studio.py generate my-cartoon --clip 3

# Force-regenerate ALL clips (even already-generated)
python studio.py generate my-cartoon --force

# Disable character consistency (no image-to-video reference)
python studio.py generate my-cartoon --no-reference
```

**What happens during generation:**
- Clip 1 → text-to-video
- Clip 2+ → extracts last frame of previous clip → image-to-video (for character consistency)
- Progress saved to `project.yaml` after each clip — **safe to interrupt and resume**
- Failed clips are retried automatically (up to `max_retries`)

---

### Merge into Final Video

```bash
# Standard merge with dissolve transitions
python studio.py merge my-cartoon

# Merge even if some clips are still pending
python studio.py merge my-cartoon --partial

# Compress for Telegram (<16MB)
python studio.py merge my-cartoon --compress

# Custom output path
python studio.py merge my-cartoon --output ~/Desktop/my-cartoon-final.mp4
```

Output: `projects/my-cartoon/output/my-cartoon_final.mp4`

---

### Upload to GCS

```bash
# Upload everything (project.yaml + clips + final video)
python studio.py upload my-cartoon

# Upload only the final render
python studio.py upload my-cartoon --no-clips

# Upload only clips (no final render)
python studio.py upload my-cartoon --no-output
```

---

### Check Status

```bash
python studio.py status my-cartoon
```

Example output:
```
============================================================
  Project: my-cartoon
  Created: 2026-02-18
  Aspect:  16:9  |  Duration: 8s
  Clips:   5 total
============================================================

  ✅ Clip #1: opening
     Status:   generated  |  Attempts: 1
     File:     clip_001.mp4 (45.2MB)
     Prompt:   A brave hero stands at the entrance of an ancient forest...

  ⏳ Clip #2: forest_walk
     Status:   pending  |  Attempts: 0
     Prompt:   The hero walks through the magical forest, leaves swirling...

  ❌ Clip #3: dragon_encounter
     Status:   failed  |  Attempts: 2
     Error:    Veo operation failed [429]: Resource exhausted
     Prompt:   A massive dragon blocks the hero's path, fire breathing...

============================================================
  Summary: 1 generated | 1 pending | 1 failed | 0 running
============================================================
```

---

### List All Projects

```bash
python studio.py list
```

---

### Verbose Logging

```bash
python studio.py generate my-cartoon --verbose
```

---

## Project YAML Format

```yaml
name: "My Cartoon Story"
created: "2026-02-18T06:00:00Z"

config:
  # Style prefix added to every prompt automatically
  style: "Colorful children's cartoon animation style, bright saturated colors..."
  aspect_ratio: "16:9"     # or "9:16" for vertical/Reels
  duration_seconds: 8      # Per clip: 4, 6, or 8 seconds
  resolution: "1280:720"   # Final render resolution
  fade_duration: 0.3       # Dissolve transition duration in seconds

clips:
  - id: 1
    scene: "scene_slug"    # A label for this scene
    prompt: "Detailed description of what happens in this clip..."
    status: "pending"      # pending | generating | generated | failed
    file: null             # Path populated after generation
    attempts: 0            # Incremented on each generation attempt
    last_error: null       # Error message if failed
```

### Clip Status Lifecycle

```
pending → generating → generated ✅
                    ↘→ failed → (retry → pending)
```

---

## Example: Luna and the Stolen Stars

A complete 10-clip example story is included:

```bash
# Copy the example project
mkdir -p projects/luna-stolen-stars/{clips,frames,output}
cp examples/luna-stolen-stars.yaml projects/luna-stolen-stars/project.yaml

# Generate all 10 clips (~2-3 hours with default delays)
python studio.py generate luna-stolen-stars

# Merge into final ~80-second cartoon
python studio.py merge luna-stolen-stars
```

---

## Project Structure

```
veo-cartoon-studio/
├── studio.py              # CLI entry point
├── config.yaml            # Your config (gitignored)
├── config.example.yaml    # Template config
├── requirements.txt
├── README.md
├── .gitignore
├── lib/
│   ├── auth.py            # Google credentials loading
│   ├── veo.py             # Veo 3 API client
│   ├── gcs.py             # Google Cloud Storage client
│   ├── stitcher.py        # ffmpeg-based video stitching
│   └── project.py         # Project state management
├── examples/
│   └── luna-stolen-stars.yaml   # Full 10-clip example
└── projects/              # Your projects live here (gitignored)
    └── my-cartoon/
        ├── project.yaml
        ├── clips/          # Generated .mp4 clips
        ├── frames/         # Extracted reference frames
        └── output/         # Final merged videos
```

---

## Character Consistency

By default, `generate` uses **image-to-video** for clips 2+:
1. Extract last frame from the previous clip
2. Feed it as reference image to Veo
3. This helps maintain character/scene continuity

Disable with `--no-reference` if you want each clip fully independent.

---

## Troubleshooting

### `config.yaml not found`
```bash
cp config.example.yaml config.yaml
# Edit with your GCP project details
```

### `ffmpeg not found`
```bash
sudo apt install ffmpeg   # Ubuntu
brew install ffmpeg       # macOS
```

### `403 Forbidden` / `Vertex AI not enabled`
- Enable Vertex AI API: `gcloud services enable aiplatform.googleapis.com`
- Ensure SA has `roles/aiplatform.user`

### `429 Resource Exhausted`
- Increase `veo.clip_delay_seconds` in config.yaml
- Veo 3 has strict rate limits — try `clip_delay_seconds: 30`

### `Operation timed out`
- Increase `veo.poll_max_wait` in config.yaml (default 700s)
- Veo occasionally takes 10-15 minutes per clip

### Clips generated but merge fails
```bash
python studio.py merge my-cartoon --verbose
# Check if all clip files exist on disk
python studio.py status my-cartoon
```

### Resume interrupted generation
Generation is automatically resumable — just run `generate` again:
```bash
python studio.py generate my-cartoon
# Skips already-generated clips, retries failed ones
```

---

## Tips for Great Cartoons

1. **Be specific in prompts** — Describe camera angle, lighting, character expressions, movement
2. **Consistent style** — Set a detailed `config.style` that describes your visual style once
3. **Character descriptions** — Describe your character consistently in every clip prompt
4. **Action verbs** — Use "walks", "flies", "reaches", "turns" — Veo responds well to motion
5. **Shorter clips** — 8s clips work best; Veo quality drops on very long generations
6. **Review frames** — Check extracted frames in `projects/<name>/frames/` for consistency

---

## License

MIT © 2026
