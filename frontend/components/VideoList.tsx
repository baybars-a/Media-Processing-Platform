"use client";

import type { Video } from "@/lib/api";

function formatSize(bytes: number): string {
  if (bytes >= 1 << 30) return `${(bytes / (1 << 30)).toFixed(1)} GiB`;
  if (bytes >= 1 << 20) return `${(bytes / (1 << 20)).toFixed(1)} MiB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KiB`;
}

export function VideoList({
  videos,
  selectedId,
  onSelect,
}: {
  videos: Video[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  return (
    <div className="panel">
      <h2>Videos</h2>
      {videos.length === 0 && <p className="hint">Nothing yet — upload a video above.</p>}
      <div className="vlist">
        {videos.map((video) => (
          <button
            key={video.id}
            className={`vitem ${video.id === selectedId ? "selected" : ""}`}
            onClick={() => onSelect(video.id)}
          >
            <span className="name">{video.original_filename}</span>
            <span className="row">
              <span className="hint">{formatSize(video.size_bytes)}</span>
              <span className={`badge ${video.status}`}>{video.status}</span>
            </span>
          </button>
        ))}
      </div>
    </div>
  );
}
