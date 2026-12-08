#!/usr/bin/env node
// Checks update bundles against the updater public key the app is built with.
//
//   node verify-updater-signature.mjs <tauri.conf.json> <bundle.sig>...
//
// An installed app accepts an update only when the bundle's signature verifies against
// `plugins.updater.pubkey`. A TAURI_SIGNING_PRIVATE_KEY that does not belong to that public
// key still produces well-formed `.sig` files, so the release workflow runs this before it
// publishes anything.
//
// Both values are minisign files, base64-encoded as a whole:
// - public key: the algorithm ("Ed"), an 8-byte key ID and the 32-byte Ed25519 key;
// - signature: the algorithm ("ED" signs the bundle's BLAKE2b-512 digest, "Ed" the bundle
//   itself), the key ID and the 64-byte signature, then a trusted comment that a second,
//   global signature covers together with the first.
import { createHash, createPublicKey, verify } from 'node:crypto';
import { createReadStream, readFileSync } from 'node:fs';
import { basename } from 'node:path';

const UNTRUSTED = 'untrusted comment: ';
const TRUSTED = 'trusted comment: ';

function minisignLines(base64, what) {
  const text = Buffer.from(base64.trim(), 'base64').toString('utf8');
  const lines = text.split('\n').map((line) => line.replace(/\r$/, ''));
  if (!lines[0]?.startsWith(UNTRUSTED)) {
    throw new Error(`${what} is not a base64-encoded minisign file`);
  }
  return lines;
}

// minisign prints key IDs as the little-endian 64-bit number they encode.
const keyIdHex = (bytes) => Buffer.from(bytes).reverse().toString('hex').toUpperCase();

function parsePublicKey(base64) {
  const bytes = Buffer.from(minisignLines(base64, 'the updater public key')[1] ?? '', 'base64');
  if (bytes.length !== 42 || bytes.toString('latin1', 0, 2) !== 'Ed') {
    throw new Error('the updater public key is not an Ed25519 minisign key');
  }
  const x = bytes.subarray(10).toString('base64url');
  return {
    keyId: bytes.subarray(2, 10),
    key: createPublicKey({ key: { kty: 'OKP', crv: 'Ed25519', x }, format: 'jwk' }),
  };
}

function parseSignature(base64) {
  const lines = minisignLines(base64, 'the signature');
  const bytes = Buffer.from(lines[1] ?? '', 'base64');
  const algorithm = bytes.toString('latin1', 0, 2);
  if (bytes.length !== 74 || (algorithm !== 'ED' && algorithm !== 'Ed')) {
    throw new Error('the signature is not an Ed25519 minisign signature');
  }
  const trusted = lines[2] ?? '';
  const globalSignature = Buffer.from(lines[3] ?? '', 'base64');
  if (!trusted.startsWith(TRUSTED) || globalSignature.length !== 64) {
    throw new Error('the signature has no signed trusted comment');
  }
  return {
    algorithm,
    keyId: bytes.subarray(2, 10),
    signature: bytes.subarray(10),
    trustedComment: Buffer.from(trusted.slice(TRUSTED.length), 'utf8'),
    globalSignature,
  };
}

async function signedMessage(path, algorithm) {
  if (algorithm === 'Ed') return readFileSync(path);
  // Bundles run to hundreds of megabytes: hash them as a stream.
  const hash = createHash('blake2b512');
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  return hash.digest();
}

async function verifyBundle(publicKey, bundlePath, signatureBase64) {
  const sig = parseSignature(signatureBase64);
  if (!sig.keyId.equals(publicKey.keyId)) {
    throw new Error(
      `signed with key ${keyIdHex(sig.keyId)}, but the app trusts key ${keyIdHex(publicKey.keyId)}`,
    );
  }
  const message = await signedMessage(bundlePath, sig.algorithm);
  if (!verify(null, message, publicKey.key, sig.signature)) {
    throw new Error('the signature does not match the bundle');
  }
  const comment = Buffer.concat([sig.signature, sig.trustedComment]);
  if (!verify(null, comment, publicKey.key, sig.globalSignature)) {
    throw new Error('the signature of the trusted comment is invalid');
  }
}

async function main([configPath, ...signaturePaths]) {
  if (!configPath || signaturePaths.length === 0) {
    throw new Error('usage: verify-updater-signature.mjs <tauri.conf.json> <bundle.sig>...');
  }
  const pubkey = JSON.parse(readFileSync(configPath, 'utf8'))?.plugins?.updater?.pubkey;
  if (typeof pubkey !== 'string' || !pubkey.trim()) {
    throw new Error(`${configPath} has no plugins.updater.pubkey`);
  }
  const publicKey = parsePublicKey(pubkey);
  for (const signaturePath of signaturePaths) {
    if (!signaturePath.endsWith('.sig')) {
      throw new Error(`${signaturePath} is not a .sig file`);
    }
    const bundlePath = signaturePath.slice(0, -'.sig'.length);
    try {
      await verifyBundle(publicKey, bundlePath, readFileSync(signaturePath, 'utf8'));
    } catch (error) {
      throw new Error(`${basename(bundlePath)}: ${error.message}`);
    }
    console.log(`${basename(bundlePath)}: verified with updater key ${keyIdHex(publicKey.keyId)}`);
  }
}

main(process.argv.slice(2)).catch((error) => {
  console.error(`error: ${error.message}`);
  process.exit(1);
});
