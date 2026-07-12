"use client";

import { useCallback, useEffect, useState } from "react";
import { api, ApiError, type Asset, type Job, type Video } from "@/lib/api";

const ACTIVE = new Set(["queued", "running", "processing"]);

export function VideoDetail({
  token,
  videoId,
  onChanged,
}: {
  token: string;
  videoId: string;
  onChanged: () => void;
}) {
  const [video, setVideo] = useState<Video | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [assets, setAssets] = useState<Asset[]>([]);
  const [playback, setPlayback] = useState<{ video: string; captions?: string } | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const [v, jobs, assetList] = await Promise.all([
        api.getVideo(token, videoId),
        api.listJobs(token, videoId),
        api.listAssets(token, videoId),
      ]);
      setVideo(v);
      setJob(jobs[0] ?? null);
      setAssets(assetList);
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    }
  }, [token, videoId]);

  // Poll while anything is active; settle down once terminal.
  useEffect(() => {
    setPlayback(null);
    void refresh();
    const timer = setInterval(() => {
      void refresh();
    }, 2000);
    return () => clearInterval(timer);
  }, [refresh]);

  // Resolve presigned playback URLs once the video is ready.
  useEffect(() => {
    if (video?.status !== "ready" || playback) return;
    const compressed = assets.find((a) => a.kind === "compressed_video");
    if (!compressed) return;
    const captions = assets.find((a) => a.kind === "captions");
    void (async () => {
      const videoUrl = (await api.downloadUrl(token, compressed.id)).download_url;
      const captionsUrl = captions
        ? (await api.downloadUrl(token, captions.id)).download_url
        : undefined;
      setPlayback({ video: videoUrl, captions: captionsUrl });
    })();
  }, [video?.status, assets, playback, token]);

  async function download(asset: Asset) {
    const { download_url } = await api.downloadUrl(token, asset.id);
    window.open(download_url, "_blank");
  }

  if (!video) return <div className="panel">{error ?? "loading…"}</div>;

  const active = ACTIVE.has(video.status) || (job !== null && ACTIVE.has(job.status));
  const failedTask = job?.tasks.find((t) => t.status === "failed");

  return (
    <div>
      <div className="panel">
        <div className="row spread">
          <h2 style={{ margin: 0 }}>{video.original_filename}</h2>
          <span className={`badge ${video.status}`}>{video.status}</span>
        </div>
        {video.duration_seconds != null && (
          <p className="hint">duration {Number(video.duration_seconds).toFixed(1)}s</p>
        )}
        <div className="row" style={{ marginTop: 10 }}>
          {job && ACTIVE.has(job.status) && (
            <button
              className="danger"
              onClick={async () => {
                await api.cancelJob(token, job.id).catch(() => undefined);
                await refresh();
                onChanged();
              }}
            >
              Cancel job
            </button>
          )}
          {!active && (
            <button
              className="ghost"
              onClick={async () => {
                await api.rerun(token, videoId).catch(() => undefined);
                await refresh();
                onChanged();
              }}
            >
              Re-run pipeline
            </button>
          )}
        </div>
      </div>

      {job && (
        <div className="panel">
          <div className="row spread">
            <h2 style={{ margin: 0 }}>
              Pipeline · {job.progress.succeeded}/{job.progress.total_tasks}
            </h2>
            <span className={`badge ${job.status}`}>{job.status}</span>
          </div>
          <div className="tasks" style={{ marginTop: 12 }}>
            {job.tasks.map((task) => (
              <span key={task.name} className={`task ${task.status}`} title={task.error ?? ""}>
                <span className="dot" />
                {task.name}
                {task.attempts > 1 && <span className="attempts">×{task.attempts}</span>}
              </span>
            ))}
          </div>
          {failedTask && (
            <div className="taskerr">
              {failedTask.name}: {failedTask.error}
            </div>
          )}
        </div>
      )}

      {playback && (
        <div className="panel">
          <h2>Playback</h2>
          {/* crossOrigin: the <track> fetch needs CORS against MinIO/S3 */}
          <video controls crossOrigin="anonymous" src={playback.video}>
            {playback.captions && (
              <track kind="captions" src={playback.captions} srcLang="en" label="English" default />
            )}
          </video>
        </div>
      )}

      {assets.length > 0 && (
        <div className="panel">
          <h2>Assets</h2>
          <div className="assets">
            {assets.map((asset) => (
              <div key={asset.id} className="asset">
                <span className="kind">{asset.kind}</span>
                <span className="row">
                  <span className="size">{Math.max(1, Math.round(asset.size_bytes / 1024))} KiB</span>
                  <a
                    href="#"
                    onClick={(e) => {
                      e.preventDefault();
                      void download(asset);
                    }}
                  >
                    download
                  </a>
                </span>
              </div>
            ))}
          </div>
        </div>
      )}
      {error && <p className="error">{error}</p>}
    </div>
  );
}
