// Typed client for the platform API. The base URL is baked at build time
// (static export); CORS on the API side allows the dashboard origin.

export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE ?? "http://localhost:8000";

export type VideoStatus =
  | "pending_upload"
  | "uploaded"
  | "processing"
  | "ready"
  | "failed";
export type JobStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled";
export type TaskStatus = JobStatus | "pending";

export interface Video {
  id: string;
  original_filename: string;
  size_bytes: number;
  content_type: string;
  duration_seconds: number | null;
  status: VideoStatus;
  created_at: string;
}

export interface TaskInfo {
  name: string;
  status: TaskStatus;
  attempts: number;
  error: string | null;
  queued_at: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface Job {
  id: string;
  video_id: string;
  status: JobStatus;
  progress: { total_tasks: number; succeeded: number; failed: number };
  tasks: TaskInfo[];
  created_at: string;
  finished_at: string | null;
}

export interface Asset {
  id: string;
  kind: string;
  size_bytes: number;
  metadata: Record<string, unknown>;
  created_at: string;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(
  path: string,
  options: { method?: string; body?: unknown; token?: string | null } = {},
): Promise<T> {
  const headers: Record<string, string> = {};
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  if (options.token) headers["Authorization"] = `Bearer ${options.token}`;

  const response = await fetch(`${API_BASE}${path}`, {
    method: options.method ?? "GET",
    headers,
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
  });
  if (!response.ok) {
    let code = "http_error";
    let message = `${response.status}`;
    try {
      const body = await response.json();
      code = body?.error?.code ?? code;
      message = body?.error?.message ?? message;
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(response.status, code, message);
  }
  return (await response.json()) as T;
}

export const api = {
  register: (email: string, password: string) =>
    request<{ id: string }>("/v1/auth/register", {
      method: "POST",
      body: { email, password },
    }),
  login: (email: string, password: string) =>
    request<{ access_token: string }>("/v1/auth/login", {
      method: "POST",
      body: { email, password },
    }),
  listVideos: (token: string) =>
    request<{ items: Video[] }>("/v1/videos?limit=50", { token }),
  getVideo: (token: string, id: string) => request<Video>(`/v1/videos/${id}`, { token }),
  createUpload: (token: string, file: File) =>
    request<{ video_id: string; upload_url: string }>("/v1/uploads", {
      method: "POST",
      token,
      body: {
        filename: file.name,
        size_bytes: file.size,
        content_type: file.type || "video/mp4",
      },
    }),
  completeUpload: (token: string, videoId: string) =>
    request<{ job_id: string }>(`/v1/videos/${videoId}/complete`, {
      method: "POST",
      token,
    }),
  rerun: (token: string, videoId: string) =>
    request<{ job_id: string }>(`/v1/videos/${videoId}/jobs`, { method: "POST", token }),
  listJobs: (token: string, videoId: string) =>
    request<Job[]>(`/v1/videos/${videoId}/jobs`, { token }),
  cancelJob: (token: string, jobId: string) =>
    request<Job>(`/v1/jobs/${jobId}/cancel`, { method: "POST", token }),
  listAssets: (token: string, videoId: string) =>
    request<Asset[]>(`/v1/videos/${videoId}/assets`, { token }),
  downloadUrl: (token: string, assetId: string) =>
    request<{ download_url: string }>(`/v1/assets/${assetId}/download`, { token }),
};

/** Presigned PUT with real upload progress — fetch cannot report it. */
export function uploadWithProgress(
  url: string,
  file: File,
  onProgress: (fraction: number) => void,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", url);
    xhr.setRequestHeader("Content-Type", file.type || "video/mp4");
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress(event.loaded / event.total);
    };
    xhr.onload = () =>
      xhr.status >= 200 && xhr.status < 300
        ? resolve()
        : reject(new Error(`upload failed: HTTP ${xhr.status}`));
    xhr.onerror = () => reject(new Error("upload failed: network error"));
    xhr.send(file);
  });
}
