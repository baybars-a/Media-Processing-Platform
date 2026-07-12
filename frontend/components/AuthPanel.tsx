"use client";

import { useState } from "react";
import { api, ApiError } from "@/lib/api";

export function AuthPanel({ onToken }: { onToken: (token: string, email: string) => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(register: boolean) {
    setBusy(true);
    setError(null);
    try {
      if (register) await api.register(email, password);
      const { access_token } = await api.login(email, password);
      onToken(access_token, email);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "network error — is the API running?");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="panel" style={{ maxWidth: 420, margin: "10vh auto" }}>
      <h2>Sign in</h2>
      <input
        type="email"
        placeholder="email"
        value={email}
        onChange={(e) => setEmail(e.target.value)}
        autoComplete="username"
      />
      <input
        type="password"
        placeholder="password (10+ characters)"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
        autoComplete="current-password"
      />
      <div className="row">
        <button disabled={busy || !email || !password} onClick={() => submit(false)}>
          Log in
        </button>
        <button className="ghost" disabled={busy || !email || !password} onClick={() => submit(true)}>
          Register
        </button>
      </div>
      {error && <p className="error">{error}</p>}
    </div>
  );
}
