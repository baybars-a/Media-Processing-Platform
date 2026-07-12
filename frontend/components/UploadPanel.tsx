"use client";

import { useRef, useState } from "react";
import { api, ApiError, uploadWithProgress } from "@/lib/api";

export function UploadPanel({
  token,
  onUploaded,
}: {
  token: string;
  onUploaded: (videoId: string) => void;
}) {
  const fileInput = useRef<HTMLInputElement>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const [phase, setPhase] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function upload(file: File) {
    setError(null);
    try {
      setPhase("requesting upload URL");
      const { video_id, upload_url } = await api.createUpload(token, file);

      setPhase("uploading directly to object storage");
      setProgress(0);
      await uploadWithProgress(upload_url, file, setProgress);

      setPhase("starting processing pipeline");
      await api.completeUpload(token, video_id);
      onUploaded(video_id);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setPhase(null);
      setProgress(null);
      if (fileInput.current) fileInput.current.value = "";
    }
  }

  return (
    <div className="panel">
      <h2>Upload</h2>
      <input
        ref={fileInput}
        type="file"
        accept="video/mp4,video/quicktime,video/x-matroska,video/webm"
        disabled={phase !== null}
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file) void upload(file);
        }}
      />
      <p className="hint">
        The file goes straight to object storage via a presigned URL — the API
        never touches the bytes.
      </p>
      {phase && <p className="hint">{phase}…</p>}
      {progress !== null && (
        <div className="progress">
          <div style={{ width: `${Math.round(progress * 100)}%` }} />
        </div>
      )}
      {error && <p className="error">{error}</p>}
    </div>
  );
}
