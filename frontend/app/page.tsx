"use client";

import { useCallback, useEffect, useState } from "react";
import { api, ApiError, type Video } from "@/lib/api";
import { AuthPanel } from "@/components/AuthPanel";
import { UploadPanel } from "@/components/UploadPanel";
import { VideoList } from "@/components/VideoList";
import { VideoDetail } from "@/components/VideoDetail";

const TOKEN_KEY = "media-platform-token";
const EMAIL_KEY = "media-platform-email";

export default function Home() {
  const [token, setToken] = useState<string | null>(null);
  const [email, setEmail] = useState<string | null>(null);
  const [hydrated, setHydrated] = useState(false);
  const [videos, setVideos] = useState<Video[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  useEffect(() => {
    setToken(localStorage.getItem(TOKEN_KEY));
    setEmail(localStorage.getItem(EMAIL_KEY));
    setHydrated(true);
  }, []);

  const logout = useCallback(() => {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(EMAIL_KEY);
    setToken(null);
    setSelectedId(null);
    setVideos([]);
  }, []);

  const refreshVideos = useCallback(async () => {
    if (!token) return;
    try {
      const { items } = await api.listVideos(token);
      setVideos(items);
    } catch (err) {
      // An expired/invalid token sends the user back to sign-in.
      if (err instanceof ApiError && err.status === 401) logout();
    }
  }, [token, logout]);

  useEffect(() => {
    void refreshVideos();
    const timer = setInterval(() => {
      void refreshVideos();
    }, 3000);
    return () => clearInterval(timer);
  }, [refreshVideos]);

  if (!hydrated) return null;

  if (!token) {
    return (
      <main className="shell">
        <AuthPanel
          onToken={(newToken, userEmail) => {
            localStorage.setItem(TOKEN_KEY, newToken);
            localStorage.setItem(EMAIL_KEY, userEmail);
            setEmail(userEmail);
            setToken(newToken);
          }}
        />
      </main>
    );
  }

  return (
    <main className="shell">
      <div className="topbar">
        <h1>
          media<span>·</span>platform
        </h1>
        <div className="row">
          <span className="who">{email}</span>
          <button className="ghost" onClick={logout}>
            Log out
          </button>
        </div>
      </div>
      <div className="columns">
        <div>
          <UploadPanel
            token={token}
            onUploaded={(videoId) => {
              setSelectedId(videoId);
              void refreshVideos();
            }}
          />
          <VideoList videos={videos} selectedId={selectedId} onSelect={setSelectedId} />
        </div>
        <div>
          {selectedId ? (
            <VideoDetail token={token} videoId={selectedId} onChanged={refreshVideos} />
          ) : (
            <div className="panel hint">Select a video to see its pipeline and assets.</div>
          )}
        </div>
      </div>
    </main>
  );
}
