"""Short-lived, size- and checksum-bound uploads; never expose AWS account credentials."""
import base64
from datetime import datetime, timezone
from contextlib import contextmanager
import boto3
from botocore.config import Config

@contextmanager
def s3(region):
    client = boto3.client('s3', region_name=region, endpoint_url=f'https://s3.{region}.amazonaws.com', config=Config(signature_version='s3v4',
        connect_timeout=5, read_timeout=60, retries={'total_max_attempts': 2}))
    try:
        yield client
    finally:
        client.close()


def sign_upload(job):
    checksum = base64.b64encode(bytes.fromhex(job.sha256)).decode()
    fields = {'x-amz-server-side-encryption': 'AES256', 'x-amz-checksum-algorithm': 'SHA256',
              'x-amz-checksum-sha256': checksum, 'success_action_status': '201'}
    with s3(job.region) as client:
        return client.generate_presigned_post(job.bucket, job.storage_key, Fields=fields,
            Conditions=[{k: v} for k, v in fields.items()] + [['content-length-range', job.size_bytes, job.size_bytes]],
            ExpiresIn=max(1, min(900, int(((job.expires_at.replace(tzinfo=timezone.utc) if job.expires_at.tzinfo is None else job.expires_at) - datetime.now(timezone.utc)).total_seconds()))))


def verify_upload(job):
    with s3(job.region) as client:
        head = client.head_object(Bucket=job.bucket, Key=job.storage_key, ChecksumMode='ENABLED')
    return (head['ContentLength'] == job.size_bytes and head.get('ChecksumSHA256') ==
            base64.b64encode(bytes.fromhex(job.sha256)).decode() and head.get('ServerSideEncryption') == 'AES256')


def remove_staged(job):
    with s3(job.region) as client:
        client.delete_object(Bucket=job.bucket, Key=job.storage_key)
