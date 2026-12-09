import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";

interface LicenseSource {
  package?: string;
  version?: string;
  url: string;
  sha256: string;
}

// Keep the delivered notices tied to the exact locked runtime packages.
function thirdPartyNotices() {
  const licenseRoot = new URL("../licenses/third-party/", import.meta.url);
  const sources: Record<string, LicenseSource> = JSON.parse(
    readFileSync(new URL("sources.json", licenseRoot), "utf8"),
  );
  const lock: { packages: Record<string, { version: string; dev?: boolean }> } = JSON.parse(
    readFileSync(new URL("package-lock.json", import.meta.url), "utf8"),
  );
  const sections = [
    "Modelryx licenses and third-party notices",
    readFileSync(new URL("../LICENSE", import.meta.url), "utf8"),
  ];
  for (const [path, entry] of Object.entries(lock.packages)) {
    if (!path || entry.dev) continue;
    const name = path.replace(/^node_modules\//, "");
    const match = Object.entries(sources).find(
      ([, record]) => record.package === name && record.version === entry.version,
    );
    if (!match) throw new Error(`Missing license notice for ${name}@${entry.version}`);
  }
  for (const [file, record] of Object.entries(sources)) {
    if (!record.package && !file.startsWith("Draco-")) continue;
    const bytes = readFileSync(new URL(file, licenseRoot));
    if (createHash("sha256").update(bytes).digest("hex") !== record.sha256) {
      throw new Error(`License text hash mismatch: ${file}`);
    }
    sections.push(
      `${record.package ?? "Draco"} ${record.version ?? ""}\n${record.url}\n\n${bytes.toString("utf8")}`,
    );
  }
  const source = sections.join("\n\n========================================\n\n");
  return {
    name: "modelryx-third-party-notices",
    generateBundle() {
      this.emitFile({ type: "asset" as const, fileName: "third-party-licenses.txt", source });
    },
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        if (req.url?.split("?")[0] !== "/third-party-licenses.txt") return next();
        res.setHeader("Content-Type", "text/plain; charset=utf-8");
        res.end(source);
      });
    },
  } satisfies import("vite").Plugin;
}
// Content Security Policy for the built app (docs/security/browser-sessions.md). The API
// address is entered at sign-in, so connect-src allows any http(s) origin here; a web app
// host that knows its API origin should send a stricter policy header (see front-end/deploy/).
// 'wasm-unsafe-eval' and blob: workers are for the Draco mesh decoder; blob: frames, objects
// and images show PDF and PNG previews fetched with the access token.
export const contentSecurityPolicy = [
  "default-src 'self'",
  "script-src 'self' 'wasm-unsafe-eval'",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' blob: data:",
  "font-src 'self' data:",
  "connect-src 'self' http: https:",
  "worker-src 'self' blob:",
  "frame-src 'self' blob:",
  "object-src blob:",
  "base-uri 'self'",
  "form-action 'self'",
].join("; ");

// Headers for `vite preview`. The dev server only gets the ones that do not block Vite's
// inline React refresh script.
const securityHeaders = {
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Referrer-Policy": "no-referrer",
};

// Put the policy into the built index.html so it applies on any web server. Frame
// protection (frame-ancestors) only works as a header, so hosts should still send headers.
function cspMetaTag() {
  return {
    name: "modelryx-csp-meta",
    apply: "build",
    transformIndexHtml() {
      return [
        {
          tag: "meta",
          attrs: { "http-equiv": "Content-Security-Policy", content: contentSecurityPolicy },
          injectTo: "head-prepend",
        },
      ];
    },
  } satisfies import("vite").Plugin;
}

export default defineConfig({
  plugins: [react(), thirdPartyNotices(), cspMetaTag()],
  server: { port: 5173, strictPort: true, headers: securityHeaders },
  preview: {
    headers: {
      ...securityHeaders,
      "Content-Security-Policy": `${contentSecurityPolicy}; frame-ancestors 'none'`,
    },
  },
  build: {
    chunkSizeWarningLimit: 550,
    rollupOptions: {
      output: {
        manualChunks(id) {
          const path = id.replaceAll("\\", "/");
          if (path.includes("/node_modules/three/examples/")) return "three-addons";
          if (path.includes("/node_modules/three/")) return "three-core";
          return undefined;
        },
      },
    },
  },
});


