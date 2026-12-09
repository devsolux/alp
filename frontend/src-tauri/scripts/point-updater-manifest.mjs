#!/usr/bin/env node
// Points a published stable release's update manifest at its public download links.
//
//   node point-updater-manifest.mjs <latest.json> <assets.json> <owner/repo> <desktop-vX.Y.Z>
//
// tauri-action writes latest.json while the release is still a draft, so each platform's
// `url` is the API address of its asset (https://api.github.com/repos/…/releases/assets/<id>).
// Once the release is published, every asset also has a public download link
// (https://github.com/<owner/repo>/releases/download/<tag>/<file>). The desktop-latest
// channel accepts only those, so the manifest the app polls names the files of exactly
// one release. This rewrites each `url` to its asset's download link, in place.
//
// assets.json is the release's asset list, `gh api …/releases/<id>/assets --paginate
// --slurp` (pages of assets) or a plain list. Signatures cover the files, not the links,
// so they stay valid. Running it again changes nothing.
import { readFileSync, writeFileSync } from 'node:fs';

function fail(message) {
  console.error(`error: ${message}`);
  process.exit(1);
}

const [manifestPath, assetsPath, repo, tag] = process.argv.slice(2);
if (!manifestPath || !assetsPath || !repo || !tag) {
  fail('usage: point-updater-manifest.mjs <latest.json> <assets.json> <owner/repo> <desktop-vX.Y.Z>');
}
if (!/^[\w.-]+\/[\w.-]+$/.test(repo)) fail(`not an owner/repo name: ${repo}`);
if (!/^desktop-v\d+\.\d+\.\d+$/.test(tag)) fail(`not a stable desktop tag: ${tag}`);

let manifest;
let assets;
try {
  manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
  assets = JSON.parse(readFileSync(assetsPath, 'utf8')).flat();
} catch (error) {
  fail(`could not read the manifest or the asset list: ${error.message}`);
}

const platforms = manifest?.platforms;
if (!platforms || typeof platforms !== 'object' || Object.keys(platforms).length === 0) {
  fail(`${manifestPath} lists no platforms`);
}

const downloads = `https://github.com/${repo}/releases/download/${tag}/`;
const byLink = new Map();
for (const asset of assets) {
  if (asset?.url) byLink.set(asset.url, asset);
  if (asset?.browser_download_url) byLink.set(asset.browser_download_url, asset);
}

for (const [platform, entry] of Object.entries(platforms)) {
  const asset = byLink.get(entry?.url);
  if (!asset) fail(`${platform}: ${entry?.url} is not an asset of ${tag}`);
  const link = asset.browser_download_url;
  if (typeof link !== 'string' || !link.startsWith(downloads)) {
    fail(`${platform}: ${asset.name} has no public link under ${downloads}; publish the release first`);
  }
  if (decodeURIComponent(link.slice(downloads.length)) !== asset.name) {
    fail(`${platform}: the link ${link} does not name ${asset.name}`);
  }
  entry.url = link;
  console.log(`${platform}: ${asset.name}`);
}

writeFileSync(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`);
