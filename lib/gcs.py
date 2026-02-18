"""
Google Cloud Storage client.

Handles upload and download of project files (clips, final renders, frames).
Bucket name is loaded from config.yaml — never hardcoded.
"""

import logging
import os
from typing import Optional

from google.cloud import storage as gcs_lib
from google.auth.credentials import Credentials

logger = logging.getLogger(__name__)


class GCSClient:
    """
    Simple GCS client for uploading and downloading project files.

    Args:
        credentials: Google credentials object.
        bucket_name: GCS bucket name (from config.yaml).
        project_id: GCP project ID.
    """

    def __init__(
        self,
        credentials: Credentials,
        bucket_name: str,
        project_id: Optional[str] = None,
    ) -> None:
        self.bucket_name = bucket_name
        self.client = gcs_lib.Client(credentials=credentials, project=project_id)
        self.bucket = self.client.bucket(bucket_name)

    def upload_file(
        self,
        local_path: str,
        gcs_path: str,
        content_type: Optional[str] = None,
    ) -> str:
        """
        Upload a local file to GCS.

        Args:
            local_path: Path to the local file.
            gcs_path: Destination path in GCS (without gs://bucket/ prefix).
            content_type: MIME type override (auto-detected if None).

        Returns:
            Full GCS URI of the uploaded file (gs://bucket/path).

        Raises:
            FileNotFoundError: If local file does not exist.
        """
        if not os.path.isfile(local_path):
            raise FileNotFoundError(f"Upload source not found: {local_path}")

        # Auto-detect content type
        if content_type is None:
            ext = os.path.splitext(local_path)[1].lower()
            content_type = {
                ".mp4": "video/mp4",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".png": "image/png",
                ".yaml": "text/yaml",
                ".json": "application/json",
            }.get(ext, "application/octet-stream")

        size_mb = os.path.getsize(local_path) / (1024 * 1024)
        logger.info("Uploading %.1f MB: %s → gs://%s/%s", size_mb, local_path, self.bucket_name, gcs_path)

        blob = self.bucket.blob(gcs_path)
        blob.upload_from_filename(local_path, content_type=content_type)

        uri = f"gs://{self.bucket_name}/{gcs_path}"
        logger.info("Uploaded: %s", uri)
        return uri

    def download_file(
        self,
        gcs_path: str,
        local_path: str,
    ) -> str:
        """
        Download a file from GCS to a local path.

        Args:
            gcs_path: Source path in GCS (without gs://bucket/ prefix).
            local_path: Destination local file path.

        Returns:
            Local path of the downloaded file.

        Raises:
            google.cloud.exceptions.NotFound: If GCS object doesn't exist.
        """
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
        logger.info("Downloading: gs://%s/%s → %s", self.bucket_name, gcs_path, local_path)
        blob = self.bucket.blob(gcs_path)
        blob.download_to_filename(local_path)
        size_mb = os.path.getsize(local_path) / (1024 * 1024)
        logger.info("Downloaded %.1f MB: %s", size_mb, local_path)
        return local_path

    def upload_project(
        self,
        project_dir: str,
        project_name: str,
        include_clips: bool = True,
        include_output: bool = True,
    ) -> list[str]:
        """
        Upload all relevant project files to GCS.

        Uploads:
        - project.yaml
        - clips/*.mp4 (if include_clips=True)
        - output/*.mp4 (if include_output=True)

        Args:
            project_dir: Local project directory path.
            project_name: Project name (used as GCS prefix).
            include_clips: Whether to upload individual clips.
            include_output: Whether to upload final renders.

        Returns:
            List of GCS URIs that were uploaded.
        """
        uploaded: list[str] = []

        def _upload(local: str, remote: str) -> None:
            uri = self.upload_file(local, remote)
            uploaded.append(uri)

        # Upload project YAML
        yaml_path = os.path.join(project_dir, "project.yaml")
        if os.path.isfile(yaml_path):
            _upload(yaml_path, f"{project_name}/project.yaml")

        # Upload clips
        if include_clips:
            clips_dir = os.path.join(project_dir, "clips")
            if os.path.isdir(clips_dir):
                for fname in sorted(os.listdir(clips_dir)):
                    if fname.endswith(".mp4"):
                        _upload(
                            os.path.join(clips_dir, fname),
                            f"{project_name}/clips/{fname}",
                        )

        # Upload output
        if include_output:
            output_dir = os.path.join(project_dir, "output")
            if os.path.isdir(output_dir):
                for fname in sorted(os.listdir(output_dir)):
                    if fname.endswith(".mp4"):
                        _upload(
                            os.path.join(output_dir, fname),
                            f"{project_name}/output/{fname}",
                        )

        logger.info("Uploaded %d files for project '%s'", len(uploaded), project_name)
        return uploaded

    def gcs_uri(self, gcs_path: str) -> str:
        """Return full gs:// URI for a GCS path."""
        return f"gs://{self.bucket_name}/{gcs_path}"

    def blob_exists(self, gcs_path: str) -> bool:
        """Check if a GCS object exists."""
        return self.bucket.blob(gcs_path).exists()
