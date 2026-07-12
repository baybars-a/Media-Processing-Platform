# frontend

Next.js dashboard — deliberately thin (the platform is the backend):

- **Upload with a real progress bar**: metadata to the API, bytes straight to
  object storage over the presigned PUT (`XMLHttpRequest`, because `fetch`
  cannot report upload progress).
- **Live pipeline view**: per-task chips with attempts and errors, polling
  while active; cancel and re-run buttons.
- **Playback** of the compressed rendition with WebVTT captions via presigned
  URLs (`crossOrigin="anonymous"` so the `<track>` fetch passes CORS).

Architecture: a **fully static export** (`output: "export"`) served by nginx —
this is a pure API client, so there is no Node server to operate. The API base
URL is baked at build time (`NEXT_PUBLIC_API_BASE`); the API allows the
dashboard's origin via an explicit CORS allowlist (never `*`).

```bash
npm install
npm run dev          # http://localhost:3001 against http://localhost:8000
```

No business logic lives here, and none ever should.
