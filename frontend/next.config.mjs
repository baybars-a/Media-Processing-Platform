/** @type {import('next').NextConfig} */
const nextConfig = {
  // Pure API client: static export, served by nginx. No SSR server to run,
  // patch, or scale — the dashboard is files on a CDN in production.
  output: "export",
};

export default nextConfig;
