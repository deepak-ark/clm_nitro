# services/s3_service.py
import os
from pathlib import Path
from typing import Optional, List, Dict
from datetime import datetime

try:
    import boto3  # type: ignore
except Exception:  # pragma: no cover
    boto3 = None  # type: ignore


def _guess_content_type(p: Path) -> Optional[str]:
    ext = p.suffix.lower()
    if ext == ".wav":
        return "audio/wav"
    if ext == ".mp3":
        return "audio/mpeg"
    return None


def _normalize_base_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if url.startswith("http://") or url.startswith("https://"):
        return url
    return "https://" + url


class S3Uploader:
    def __init__(self):
        self.enabled = os.getenv("S3_UPLOAD_ENABLED", "0").strip() == "1"
        self.bucket = (os.getenv("S3_BUCKET", "") or "").strip()
        self.prefix = (os.getenv("S3_PREFIX", "calling") or "calling").strip().strip("/")
        # CloudFront base (optional)
        self.cdn_base = _normalize_base_url(os.getenv("S3_CLOUDFRONT_BASE", "") or "")

        self.aws_region = (os.getenv("AWS_REGION", "") or "").strip()
        self.aws_access_key_id = (os.getenv("AWS_ACCESS_KEY_ID", "") or "").strip()
        self.aws_secret_access_key = (os.getenv("AWS_SECRET_ACCESS_KEY", "") or "").strip()

        self._client = None

    def _client_or_raise(self):
        if not self.enabled:
            raise RuntimeError("S3 upload disabled (S3_UPLOAD_ENABLED != 1)")
        if not self.bucket:
            raise RuntimeError("S3_BUCKET missing")
        if boto3 is None:
            raise RuntimeError("boto3 not installed (pip install boto3)")

        if self._client is not None:
            return self._client

        kwargs = {}
        if self.aws_region:
            kwargs["region_name"] = self.aws_region

        # Only pass explicit creds if both present, else boto uses default chain (recommended)
        if self.aws_access_key_id and self.aws_secret_access_key:
            kwargs["aws_access_key_id"] = self.aws_access_key_id
            kwargs["aws_secret_access_key"] = self.aws_secret_access_key

        self._client = boto3.client("s3", **kwargs)
        return self._client

    def build_key(self, call_sid: str, filename: str) -> str:
        call_sid = (call_sid or "").strip()
        filename = (filename or "").strip().lstrip("/")
        if call_sid:
            return f"{self.prefix}/{call_sid}/{filename}"
        return f"{self.prefix}/{filename}"

    def _key_to_url(self, key: str) -> str:
        key = (key or "").lstrip("/")

        # Prefer CloudFront if configured
        if self.cdn_base:
            return f"{self.cdn_base}/{key}"

        # If bucket is private, optionally use presigned URLs
        if os.getenv("S3_PRESIGN_ENABLED", "0").strip() == "1":
            client = self._client_or_raise()
            ttl = int(os.getenv("S3_PRESIGN_TTL", "3600") or "3600")
            return client.generate_presigned_url(
                "get_object",
                Params={"Bucket": self.bucket, "Key": key},
                ExpiresIn=ttl,
            )

        # Public bucket fallback
        return f"https://{self.bucket}.s3.amazonaws.com/{key}"

    def upload_file(self, local_path: str, key: str) -> str:
        p = Path(local_path)
        if not p.exists():
            raise FileNotFoundError(str(p))

        client = self._client_or_raise()

        extra_args = {}
        ct = _guess_content_type(p)
        if ct:
            extra_args["ContentType"] = ct

        if extra_args:
            client.upload_file(str(p), self.bucket, key, ExtraArgs=extra_args)
        else:
            client.upload_file(str(p), self.bucket, key)

        return self._key_to_url(key)

    def url_for_call_file(self, call_sid: str, filename: str) -> str:
        key = self.build_key(call_sid, filename)
        return self._key_to_url(key)

    def list_recording_urls_for_call(self, call_sid: str) -> List[str]:
        """
        Lists WAV/MP3 recording objects for the given call SID and returns URLs
        (CloudFront/public/presigned depending on config).
        Requires s3:ListBucket permission if enabled.
        """
        if not call_sid or not self.enabled:
            return []

        client = self._client_or_raise()
        prefix = f"{self.prefix}/{call_sid}/"

        keys: List[Dict] = []
        token = None

        while True:
            kwargs = {"Bucket": self.bucket, "Prefix": prefix, "MaxKeys": 1000}
            if token:
                kwargs["ContinuationToken"] = token

            resp = client.list_objects_v2(**kwargs)
            for obj in resp.get("Contents", []) or []:
                k = obj.get("Key")
                if not k:
                    continue
                k = str(k)
                if k.lower().endswith((".wav", ".mp3")):
                    keys.append(
                        {
                            "key": k,
                            "last_modified": obj.get("LastModified") or datetime.min,
                        }
                    )

            if resp.get("IsTruncated"):
                token = resp.get("NextContinuationToken")
            else:
                break

        # newest first
        keys.sort(key=lambda x: x["last_modified"], reverse=True)
        return [self._key_to_url(x["key"]) for x in keys] 

        
