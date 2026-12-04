/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_API_URL?: string;
  /** `1` or `true` stops the desktop app's background update check (local development). */
  readonly VITE_ALP_NO_UPDATER?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}

/** The release version from package.json, set by `define` in vite.config.ts. */
declare const __APP_VERSION__: string;
