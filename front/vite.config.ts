import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { createHash } from "node:crypto";
import { createReadStream, readdirSync, readFileSync } from "node:fs";

interface LicenseSource {
  package?: string;
  version?: string;
  url: string;
  sha256: string;
}

// Keep the delivered notices tied to the exact locked runtime packages.
function thirdPartyNotices() {
  const licenseRoot = new URL("./licenses/third-party/", import.meta.url);
  const sources: Record<string, LicenseSource> = JSON.parse(
    readFileSync(new URL("sources.json", licenseRoot), "utf8"),
  );
  const lock: { packages: Record<string, { version: string; dev?: boolean }> } = JSON.parse(
    readFileSync(new URL("package-lock.json", import.meta.url), "utf8"),
  );
  const sections = [
    "Modelryx licenses and third-party notices",
    readFileSync(new URL("./LICENSE", import.meta.url), "utf8"),
  ];
  for (const [path, entry] of Object.entries(lock.packages)) {
    if (!path || entry.dev) continue;
    const name = path.replace(/^node_modules\//, "");
    // PDF.js uses this canvas only in Node.js; it is never part of the browser bundle.
    if (name.startsWith("@napi-rs/canvas")) continue;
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

// PDF.js loads these on demand: character maps (CJK text), standard fonts that a PDF does not
// embed, decoders for scanned images, and color profiles. src/drawing/pdfEngine.ts builds the
// same versioned address, so the files can be cached like other hashed assets.
function pdfjsAssets() {
  const packageRoot = new URL("./node_modules/pdfjs-dist/", import.meta.url);
  const { version } = JSON.parse(readFileSync(new URL("package.json", packageRoot), "utf8"));
  const files = ["cmaps", "standard_fonts", "wasm", "iccs"].flatMap((folder) =>
    readdirSync(new URL(`${folder}/`, packageRoot))
      // QuickJS runs scripts inside PDFs, which the drawing viewer does not support.
      .filter((file) => !/quickjs/i.test(file))
      .map((file) => `${folder}/${file}`),
  );
  const prefix = `assets/pdfjs-${version}/`;
  const types: Record<string, string> = {
    js: "text/javascript",
    wasm: "application/wasm",
  };
  return {
    name: "modelryx-pdfjs-assets",
    generateBundle() {
      for (const file of files) {
        this.emitFile({
          type: "asset" as const,
          fileName: prefix + file,
          source: readFileSync(new URL(file, packageRoot)),
        });
      }
    },
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const path = req.url?.split("?")[0].slice(1) ?? "";
        const file = path.startsWith(prefix) ? path.slice(prefix.length) : "";
        if (!files.includes(file)) return next();
        const type = types[file.split(".").pop() ?? ""] ?? "application/octet-stream";
        res.setHeader("Content-Type", type);
        createReadStream(new URL(file, packageRoot)).pipe(res);
      });
    },
  } satisfies import("vite").Plugin;
}

// The PDF.js stylesheet is global. It styles a ".sidebar", which is also the app's navigation, and
// makes the page follow the system color scheme instead of the theme chosen in the app.
function isolatePdfjsStyles() {
  return {
    name: "modelryx-pdfjs-styles",
    enforce: "pre" as const,
    transform(code, id) {
      if (!id.replaceAll("\\", "/").includes("/pdfjs-dist/legacy/web/pdf_viewer.css")) return;
      return {
        code: code
          .replace(/\.sidebar(?![\w-])/g, ".pdfjs-sidebar")
          .replace(/^( *)color-scheme: light dark;/gm, "$1"),
        map: null,
      };
    },
  } satisfies import("vite").Plugin;
}

// Content Security Policy for the built app (docs/security/browser-sessions.md). The API
// address is entered at sign-in, so connect-src allows any http(s) origin here; a web app
// host that knows its API origin should send a stricter policy header (see front/deploy/).
// 'wasm-unsafe-eval' is for the Draco mesh decoder and PDF.js image decoders, and blob: workers
// for Draco; blob: images show PNG previews fetched with the access token, and blob: frames and
// objects let the browser's own PDF viewer show a drawing opened in a new tab.
export const contentSecurityPolicy = [
  "default-src 'self'",
  "script-src 'self' 'wasm-unsafe-eval'",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' blob: data:",
  "font-src 'self' data:",
  "connect-src 'self' http: https:",
  "worker-src 'self' blob:",
  // modelryx-cad: starts the Local CAD Agent from a hidden frame.
  "frame-src 'self' blob: modelryx-cad:",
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
  plugins: [react(), thirdPartyNotices(), pdfjsAssets(), isolatePdfjsStyles(), cspMetaTag()],
  server: { port: 5173, strictPort: true, headers: securityHeaders },
  preview: {
    headers: {
      ...securityHeaders,
      "Content-Security-Policy": `${contentSecurityPolicy}; frame-ancestors 'none'`,
    },
  },
  worker: { format: "es" },
  build: {
    chunkSizeWarningLimit: 550,
    rollupOptions: {
      output: {
        manualChunks(id) {
          const path = id.replaceAll("\\", "/");
          if (path.includes("/node_modules/three/examples/")) return "three-addons";
          if (path.includes("/node_modules/three/")) return "three-core";
          if (path.includes("/node_modules/pdfjs-dist/legacy/build/")) return "pdfjs-core";
          if (path.includes("/node_modules/pdfjs-dist/legacy/web/")) return "pdfjs-viewer";
          return undefined;
        },
      },
    },
  },
});


