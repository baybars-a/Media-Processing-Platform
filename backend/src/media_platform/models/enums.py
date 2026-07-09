import enum


class VideoStatus(enum.StrEnum):
    PENDING_UPLOAD = "pending_upload"
    UPLOADED = "uploaded"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class JobStatus(enum.StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskStatus(enum.StrEnum):
    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskName(enum.StrEnum):
    PROBE = "probe"
    TRANSCODE = "transcode"
    THUMBNAIL = "thumbnail"
    EXTRACT_AUDIO = "extract_audio"
    TRANSCRIBE = "transcribe"
    GENERATE_CAPTIONS = "generate_captions"
    DETECT_HIGHLIGHTS = "detect_highlights"


class AssetKind(enum.StrEnum):
    COMPRESSED_VIDEO = "compressed_video"
    THUMBNAIL = "thumbnail"
    AUDIO = "audio"
    TRANSCRIPT = "transcript"
    CAPTIONS = "captions"
    HIGHLIGHTS = "highlights"
