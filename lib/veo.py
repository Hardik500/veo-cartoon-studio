"""
Google Veo 3 API client.

Handles:
- Text-to-video generation
- Image-to-video generation (for character consistency)
- Video extension
- Long-poll of operations
- Saving clips (inline base64 OR GCS URI)
- Retry logic with exponential backoff
"""

import base64
import logging
import os
import time
from typing import Any, Dict, Optional

import requests

from .auth import get_access_token

logger = logging.getLogger(__name__)

# Vertex AI endpoint template
_PREDICT_URL = (
    "https://{location}-aiplatform.googleapis.com/v1/projects/{project_id}"
    "/locations/{location}/publishers/google/models/{model}:predictLongRunning"
)
_FETCH_OP_URL = (
    "https://{location}-aiplatform.googleapis.com/v1/{op_name}:fetchPredictOperation"
)


class VeoClient:
    """
    Client for Google Veo video generation via Vertex AI.

    Args:
        credentials: Google credentials object.
        project_id: GCP project ID.
        location: GCP region (e.g. 'us-central1').
        model_generate: Model for text/image-to-video generation.
        model_extend: Model for video extension.
        clip_delay_seconds: Seconds to wait between clip submissions.
        max_retries: Max submission retries per clip.
        poll_max_wait: Max seconds to poll an operation before timeout.
    """

    def __init__(
        self,
        credentials: Any,
        project_id: str,
        location: str = "us-central1",
        model_generate: str = "veo-3.0-generate-preview",
        model_extend: str = "veo-3.1-generate-preview",
        clip_delay_seconds: int = 10,
        max_retries: int = 2,
        poll_max_wait: int = 700,
    ) -> None:
        self.credentials = credentials
        self.project_id = project_id
        self.location = location
        self.model_generate = model_generate
        self.model_extend = model_extend
        self.clip_delay_seconds = clip_delay_seconds
        self.max_retries = max_retries
        self.poll_max_wait = poll_max_wait

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _headers(self) -> Dict[str, str]:
        """Return authenticated HTTP headers."""
        token = get_access_token(self.credentials)
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

    def _predict_url(self, model: str) -> str:
        return _PREDICT_URL.format(
            location=self.location,
            project_id=self.project_id,
            model=model,
        )

    def _fetch_op_url(self, op_name: str) -> str:
        return _FETCH_OP_URL.format(
            location=self.location,
            op_name=op_name,
        )

    def _post_with_retry(self, url: str, payload: Dict) -> Dict:
        """
        POST to Vertex AI with retry + exponential backoff.

        Args:
            url: Endpoint URL.
            payload: JSON payload dict.

        Returns:
            Parsed JSON response.

        Raises:
            RuntimeError: If all retries exhausted.
        """
        last_error: Optional[Exception] = None
        for attempt in range(1, self.max_retries + 2):  # +2 → at least 1 real attempt
            try:
                resp = requests.post(
                    url,
                    headers=self._headers(),
                    json=payload,
                    timeout=120,
                )
                if resp.status_code == 429:
                    wait = 30 * attempt
                    logger.warning("Rate limited (429). Waiting %ds before retry %d...", wait, attempt)
                    time.sleep(wait)
                    continue
                if resp.status_code >= 500:
                    wait = 10 * attempt
                    logger.warning("Server error %d. Waiting %ds before retry %d...", resp.status_code, wait, attempt)
                    time.sleep(wait)
                    continue
                resp.raise_for_status()
                return resp.json()
            except requests.RequestException as exc:
                last_error = exc
                wait = 10 * attempt
                logger.warning("Request failed (attempt %d/%d): %s. Retrying in %ds...",
                               attempt, self.max_retries + 1, exc, wait)
                time.sleep(wait)

        raise RuntimeError(f"All {self.max_retries + 1} attempts failed. Last error: {last_error}")

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def submit_text_to_video(
        self,
        prompt: str,
        aspect_ratio: str = "16:9",
        duration: int = 8,
        gcs_output_prefix: Optional[str] = None,
    ) -> str:
        """
        Submit a text-to-video generation request.

        Args:
            prompt: Text description of the video to generate.
            aspect_ratio: '16:9' or '9:16'.
            duration: Duration in seconds (4, 6, or 8).
            gcs_output_prefix: Optional GCS URI prefix for output storage.

        Returns:
            Operation name string (used to poll for results).
        """
        logger.info("Submitting text-to-video: %.80s...", prompt)

        parameters: Dict[str, Any] = {
            "aspectRatio": aspect_ratio,
            "durationSeconds": str(duration),
        }
        if gcs_output_prefix:
            parameters["storageUri"] = gcs_output_prefix

        payload: Dict[str, Any] = {
            "instances": [{"prompt": prompt}],
            "parameters": parameters,
        }

        url = self._predict_url(self.model_generate)
        response = self._post_with_retry(url, payload)
        op_name = response.get("name", "")
        if not op_name:
            raise RuntimeError(f"No operation name in response: {response}")
        logger.info("Operation submitted: %s", op_name)
        return op_name

    def submit_image_to_video(
        self,
        prompt: str,
        image_path: str,
        aspect_ratio: str = "16:9",
        duration: int = 8,
        gcs_output_prefix: Optional[str] = None,
    ) -> str:
        """
        Submit an image-to-video generation request.

        Uses the last frame of the previous clip as a reference image
        for character/scene consistency.

        Args:
            prompt: Text description of the video to generate.
            image_path: Local path to the reference image (PNG/JPG).
            aspect_ratio: '16:9' or '9:16'.
            duration: Duration in seconds (4, 6, or 8).
            gcs_output_prefix: Optional GCS URI prefix for output storage.

        Returns:
            Operation name string.
        """
        if not os.path.isfile(image_path):
            raise FileNotFoundError(f"Reference image not found: {image_path}")

        logger.info("Submitting image-to-video with reference: %s", image_path)

        # Read and encode image
        with open(image_path, "rb") as f:
            image_bytes = f.read()
        image_b64 = base64.b64encode(image_bytes).decode("utf-8")

        # Detect MIME type from extension
        ext = os.path.splitext(image_path)[1].lower()
        mime_map = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
        mime_type = mime_map.get(ext, "image/jpeg")

        parameters: Dict[str, Any] = {
            "aspectRatio": aspect_ratio,
            "durationSeconds": str(duration),
        }
        if gcs_output_prefix:
            parameters["storageUri"] = gcs_output_prefix

        payload: Dict[str, Any] = {
            "instances": [
                {
                    "prompt": prompt,
                    "image": {
                        "bytesBase64Encoded": image_b64,
                        "mimeType": mime_type,
                    },
                }
            ],
            "parameters": parameters,
        }

        url = self._predict_url(self.model_generate)
        response = self._post_with_retry(url, payload)
        op_name = response.get("name", "")
        if not op_name:
            raise RuntimeError(f"No operation name in response: {response}")
        logger.info("Operation submitted: %s", op_name)
        return op_name

    def submit_extension(
        self,
        prompt: str,
        video_gcs_uri: str,
        gcs_output_prefix: str,
        duration: int = 7,
    ) -> str:
        """
        Submit a video extension request (extend an existing clip).

        Uses veo-3.1-generate-preview which supports video conditioning.

        Args:
            prompt: Text description of how to extend the video.
            video_gcs_uri: GCS URI of the source video to extend.
            gcs_output_prefix: GCS URI prefix for output.
            duration: Extension duration in seconds.

        Returns:
            Operation name string.
        """
        logger.info("Submitting video extension from: %s", video_gcs_uri)

        payload: Dict[str, Any] = {
            "instances": [
                {
                    "prompt": prompt,
                    "video": {
                        "gcsUri": video_gcs_uri,
                    },
                }
            ],
            "parameters": {
                "durationSeconds": str(duration),
                "storageUri": gcs_output_prefix,
            },
        }

        url = self._predict_url(self.model_extend)
        response = self._post_with_retry(url, payload)
        op_name = response.get("name", "")
        if not op_name:
            raise RuntimeError(f"No operation name in response: {response}")
        logger.info("Extension operation submitted: %s", op_name)
        return op_name

    def poll_operation(
        self,
        op_name: str,
        model: Optional[str] = None,
        max_wait: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Poll a long-running Veo operation until completion or timeout.

        Uses the fetchPredictOperation endpoint (NOT the regular operations endpoint).

        Args:
            op_name: The operation name returned by submit_*.
            model: Model name (defaults to model_generate).
            max_wait: Max seconds to wait (defaults to self.poll_max_wait).

        Returns:
            Operation result dict containing video data.

        Raises:
            TimeoutError: If operation doesn't complete within max_wait.
            RuntimeError: If operation reports an error.
        """
        if model is None:
            model = self.model_generate
        if max_wait is None:
            max_wait = self.poll_max_wait

        url = self._fetch_op_url(op_name)
        payload = {"operationName": op_name}

        start = time.time()
        poll_interval = 10  # Start with 10s intervals
        attempt = 0

        logger.info("Polling operation: %s (max_wait=%ds)", op_name, max_wait)

        while True:
            elapsed = time.time() - start
            if elapsed > max_wait:
                raise TimeoutError(
                    f"Operation timed out after {elapsed:.0f}s: {op_name}"
                )

            attempt += 1
            try:
                resp = requests.post(
                    url,
                    headers=self._headers(),
                    json=payload,
                    timeout=60,
                )
                if resp.status_code == 429:
                    logger.warning("Rate limited while polling — waiting 30s")
                    time.sleep(30)
                    continue
                resp.raise_for_status()
                data = resp.json()
            except requests.RequestException as exc:
                logger.warning("Poll request failed (attempt %d): %s", attempt, exc)
                time.sleep(poll_interval)
                continue

            if data.get("done"):
                error = data.get("error")
                if error:
                    code = error.get("code", "?")
                    msg = error.get("message", "unknown error")
                    raise RuntimeError(f"Veo operation failed [{code}]: {msg}")

                logger.info("Operation complete after %.0fs.", elapsed)
                return data

            # Still running — log progress and wait
            state = data.get("metadata", {}).get("state", "PROCESSING")
            logger.info(
                "  [%ds elapsed] Status: %s — waiting %ds...",
                int(elapsed), state, poll_interval
            )
            time.sleep(poll_interval)
            # Gradually increase poll interval up to 30s
            poll_interval = min(poll_interval + 5, 30)

    def save_clip(self, result: Dict[str, Any], output_path: str) -> bool:
        """
        Save a generated video clip from a completed operation result.

        Handles both inline base64 and GCS URI responses.

        Args:
            result: Operation result dict from poll_operation().
            output_path: Local file path to write the video to.

        Returns:
            True on success, False on failure.
        """
        os.makedirs(os.path.dirname(output_path), exist_ok=True)

        try:
            # Navigate response structure
            # Typical: result.response.predictions[0].bytesBase64Encoded OR gcsUri
            response = result.get("response", {})
            predictions = response.get("predictions", [])

            if not predictions:
                # Try alternative structure
                predictions = result.get("predictions", [])

            if not predictions:
                logger.error("No predictions in operation result: %s", list(result.keys()))
                return False

            pred = predictions[0]

            # Case 1: Inline base64
            video_b64 = pred.get("bytesBase64Encoded") or pred.get("videoBytes")
            if video_b64:
                video_bytes = base64.b64decode(video_b64)
                with open(output_path, "wb") as f:
                    f.write(video_bytes)
                size_mb = len(video_bytes) / (1024 * 1024)
                logger.info("Saved clip (%.1f MB): %s", size_mb, output_path)
                return True

            # Case 2: GCS URI — download it
            gcs_uri = pred.get("gcsUri") or pred.get("videoUri")
            if gcs_uri:
                logger.info("Clip is at GCS URI: %s — downloading...", gcs_uri)
                return self._download_gcs(gcs_uri, output_path)

            logger.error("Neither bytesBase64Encoded nor gcsUri found in prediction: %s", list(pred.keys()))
            return False

        except Exception as exc:
            logger.error("Failed to save clip to %s: %s", output_path, exc)
            return False

    def _download_gcs(self, gcs_uri: str, output_path: str) -> bool:
        """
        Download a file from a GCS URI using authenticated requests.

        Args:
            gcs_uri: GCS URI like gs://bucket/path/file.mp4
            output_path: Local destination path.

        Returns:
            True on success, False on failure.
        """
        try:
            # Convert gs:// → https://storage.googleapis.com/
            if gcs_uri.startswith("gs://"):
                bucket_and_path = gcs_uri[5:]
                http_url = f"https://storage.googleapis.com/{bucket_and_path}"
            else:
                http_url = gcs_uri

            resp = requests.get(
                http_url,
                headers={"Authorization": f"Bearer {get_access_token(self.credentials)}"},
                timeout=300,
                stream=True,
            )
            resp.raise_for_status()

            total = 0
            with open(output_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=1024 * 1024):
                    f.write(chunk)
                    total += len(chunk)

            size_mb = total / (1024 * 1024)
            logger.info("Downloaded %.1f MB → %s", size_mb, output_path)
            return True

        except Exception as exc:
            logger.error("GCS download failed (%s): %s", gcs_uri, exc)
            return False
