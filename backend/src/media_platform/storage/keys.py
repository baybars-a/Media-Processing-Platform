"""Object-key conventions. Keys are always server-generated (never derived
from client-supplied filenames) and deterministic per (video, purpose), which
is half of the idempotency story (ADR-0004)."""

from uuid import UUID

from media_platform.models.enums import AssetKind

# Server-chosen extension by declared content type; the client's filename is
# metadata, never a path component.
_EXTENSION_FOR_CONTENT_TYPE = {
    "video/mp4": "mp4",
    "video/quicktime": "mov",
    "video/x-matroska": "mkv",
    "video/webm": "webm",
}

_ASSET_FILENAMES = {
    AssetKind.COMPRESSED_VIDEO: "compressed.mp4",
    AssetKind.THUMBNAIL: "thumbnail.jpg",
    AssetKind.AUDIO: "audio.wav",
    AssetKind.TRANSCRIPT: "transcript.json",
    AssetKind.CAPTIONS: "captions.vtt",
    AssetKind.HIGHLIGHTS: "highlights.json",
}

ASSET_CONTENT_TYPES = {
    AssetKind.COMPRESSED_VIDEO: "video/mp4",
    AssetKind.THUMBNAIL: "image/jpeg",
    AssetKind.AUDIO: "audio/wav",
    AssetKind.TRANSCRIPT: "application/json",
    AssetKind.CAPTIONS: "text/vtt",
    AssetKind.HIGHLIGHTS: "application/json",
}


def extension_for(content_type: str) -> str | None:
    return _EXTENSION_FOR_CONTENT_TYPE.get(content_type)


def raw_video_key(video_id: UUID, content_type: str) -> str:
    ext = _EXTENSION_FOR_CONTENT_TYPE[content_type]
    return f"raw/{video_id}/original.{ext}"


def asset_key(video_id: UUID, kind: AssetKind) -> str:
    return f"assets/{video_id}/{_ASSET_FILENAMES[kind]}"
