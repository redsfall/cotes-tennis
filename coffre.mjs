// Chiffre ou déchiffre un fichier avec le mot de passe du site (secret SITE_PASSWORD).
// Usage : node coffre.mjs fermer <source> <coffre>   |   node coffre.mjs ouvrir <coffre> <destination>
// Format : 16 octets de sel, 12 octets d'IV, puis AES-256-GCM du contenu compressé (gzip).
import { readFileSync, writeFileSync } from "node:fs";
import { gzipSync, gunzipSync } from "node:zlib";
import { webcrypto as crypto, createHash } from "node:crypto";

const [action, from, to] = process.argv.slice(2);
const password = (process.env.SITE_PASSWORD || "").trim();
if (password.length < 12) {
  console.error("Le secret SITE_PASSWORD doit contenir au moins 12 caractères.");
  process.exit(2);
}

async function makeKey(salt) {
  const base = await crypto.subtle.importKey("raw", new TextEncoder().encode(password), "PBKDF2", false, ["deriveKey"]);
  return crypto.subtle.deriveKey({ name: "PBKDF2", hash: "SHA-256", salt, iterations: 600000 }, base,
    { name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]);
}

const input = readFileSync(from);
if (action === "fermer") {
  // Sel propre à ce dépôt et stable : le navigateur peut garder l'accès d'un relevé à l'autre.
  const salt = createHash("sha256").update(`cotes-tennis:${process.env.GITHUB_REPOSITORY || "local"}`).digest().subarray(0, 16);
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const sealed = await crypto.subtle.encrypt({ name: "AES-GCM", iv }, await makeKey(salt), gzipSync(input));
  writeFileSync(to, Buffer.concat([salt, iv, Buffer.from(sealed)]));
} else if (action === "ouvrir") {
  const key = await makeKey(input.subarray(0, 16));
  try {
    const plain = await crypto.subtle.decrypt({ name: "AES-GCM", iv: input.subarray(16, 28) }, key, input.subarray(28));
    writeFileSync(to, gunzipSync(Buffer.from(plain)));
  } catch {
    console.error("Coffre illisible avec ce mot de passe.");
    process.exit(3);
  }
} else {
  console.error("Action inconnue.");
  process.exit(1);
}
