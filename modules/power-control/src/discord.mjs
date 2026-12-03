import crypto from 'node:crypto';

const ED25519_SPKI_PREFIX = Buffer.from('302a300506032b6570032100', 'hex');
const PUBLIC_KEY_HEX = /^[0-9a-f]{64}$/i;
const SIGNATURE_HEX = /^[0-9a-f]{128}$/i;
const MAX_TIMESTAMP_SKEW_SECONDS = 300;

export function headerValue(headers, name) {
  const wanted = name.toLowerCase();
  for (const [key, value] of Object.entries(headers ?? {})) {
    if (key.toLowerCase() === wanted) return value;
  }
  return undefined;
}

function bodyBytes(event) {
  const body = event?.body ?? '';
  return event?.isBase64Encoded ? Buffer.from(body, 'base64') : Buffer.from(body, 'utf8');
}

export function verifyDiscordRequest(event, publicKeyHex, nowMs = Date.now()) {
  const body = bodyBytes(event);
  const signatureHex = headerValue(event?.headers, 'x-signature-ed25519');
  const timestamp = headerValue(event?.headers, 'x-signature-timestamp');

  if (!signatureHex || !timestamp || !SIGNATURE_HEX.test(signatureHex) || !/^\d+$/.test(timestamp)) {
    return { ok: false, body };
  }
  if (Math.abs(nowMs / 1000 - Number(timestamp)) > MAX_TIMESTAMP_SKEW_SECONDS) {
    return { ok: false, body };
  }
  if (!PUBLIC_KEY_HEX.test(publicKeyHex)) {
    return { ok: false, body };
  }

  try {
    const publicKey = crypto.createPublicKey({
      key: Buffer.concat([ED25519_SPKI_PREFIX, Buffer.from(publicKeyHex, 'hex')]),
      format: 'der',
      type: 'spki',
    });
    const signed = Buffer.concat([Buffer.from(timestamp, 'utf8'), body]);
    const signature = Buffer.from(signatureHex, 'hex');
    return { ok: crypto.verify(null, signed, publicKey, signature), body };
  } catch {
    return { ok: false, body };
  }
}

export function jsonResponse(statusCode, payload) {
  return {
    statusCode,
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(payload),
  };
}

export function interactionMessage(content, ephemeral = true, components = undefined) {
  const data = ephemeral ? { content, flags: 64 } : { content };
  if (components?.length > 0) data.components = components;
  return jsonResponse(200, { type: 4, data });
}

export function interactionUpdate(content, components = undefined) {
  const data = { content, flags: 64 };
  if (components?.length > 0) data.components = components;
  return jsonResponse(200, { type: 7, data });
}

export function interactionUserId(interaction) {
  return interaction?.member?.user?.id ?? interaction?.user?.id ?? null;
}

export function isAuthorized(interaction, allowedUsers, allowedGuilds) {
  const userId = interactionUserId(interaction);
  if (!userId || !allowedUsers.has(userId)) return false;
  if (allowedGuilds.size > 0 && !allowedGuilds.has(interaction?.guild_id)) return false;
  return true;
}
