# app/storage.py
"""Photo storage. Phones upload straight to a private bucket with a short-lived signed form.

- S3Storage: S3 or Cloudflare R2 through boto3. The signed POST fixes the Content-Type and
  limits the size, so storage itself refuses anything else (audit M6).
- MemoryStorage: development and test only; refused by config elsewhere.
"""

from dataclasses import dataclass

from flask import current_app

UPLOAD_SECONDS = 600
DOWNLOAD_SECONDS = 600


@dataclass
class StoredObject:
    size: int
    content_type: str
    data: bytes | None = None


class MemoryStorage:
    def __init__(self):
        self.objects: dict[str, StoredObject] = {}

    # In development the app posts the photo to the API itself (app/blueprints/dev_storage.py),
    # so the whole upload flow works without a bucket. Photos are lost when the server restarts.
    def presign_upload(self, key: str, mime: str, max_bytes: int) -> dict:
        return {"url": "/api/v1/dev/uploads", "fields": {"key": key, "Content-Type": mime}, "maxBytes": max_bytes}

    def put(self, key: str, size: int, content_type: str, data: bytes | None = None) -> None:
        self.objects[key] = StoredObject(size, content_type, data)

    def head(self, key: str) -> StoredObject | None:
        return self.objects.get(key)

    def presign_download(self, key: str) -> str:
        return f"/api/v1/dev/files/{key}"


class S3Storage:
    def __init__(self, endpoint: str | None, bucket: str, key_id: str, secret: str):
        import boto3
        from botocore.config import Config as BotoConfig

        self.bucket = bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=endpoint or None,
            aws_access_key_id=key_id,
            aws_secret_access_key=secret,
            config=BotoConfig(signature_version="s3v4", retries={"max_attempts": 3}),
            region_name="auto" if endpoint else None,
        )

    def presign_upload(self, key: str, mime: str, max_bytes: int) -> dict:
        post = self.client.generate_presigned_post(
            Bucket=self.bucket,
            Key=key,
            Fields={"Content-Type": mime},
            Conditions=[{"Content-Type": mime}, ["content-length-range", 1, max_bytes]],
            ExpiresIn=UPLOAD_SECONDS,
        )
        return {"url": post["url"], "fields": post["fields"], "maxBytes": max_bytes}

    def head(self, key: str) -> StoredObject | None:
        from botocore.exceptions import ClientError

        try:
            r = self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise
        return StoredObject(int(r["ContentLength"]), r.get("ContentType", ""))

    def presign_download(self, key: str) -> str:
        return self.client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.bucket, "Key": key, "ResponseContentDisposition": "attachment"},
            ExpiresIn=DOWNLOAD_SECONDS,
        )


def get_storage():
    ext = current_app.extensions
    if "storage" not in ext:
        cfg = current_app.config
        if cfg["STORAGE_BACKEND"] == "s3":
            ext["storage"] = S3Storage(
                cfg["STORAGE_ENDPOINT"], cfg["STORAGE_BUCKET"], cfg["STORAGE_KEY"], cfg["STORAGE_SECRET"]
            )
        else:
            ext["storage"] = MemoryStorage()
    return ext["storage"]
