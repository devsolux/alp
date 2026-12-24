/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_API_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}

/** The release version from package.json, set by `define` in vite.config.ts. */
declare const __APP_VERSION__: string;
