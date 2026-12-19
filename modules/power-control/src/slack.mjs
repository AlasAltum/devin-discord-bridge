import crypto from 'node:crypto';

const MAX_TIMESTAMP_SKEW_SECONDS = 300;
const SLACK_SIGNATURE = /^v0=[0-9a-f]{64}$/;

function headerValue(headers, name) {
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

export function hasSlackHeaders(event) {
  return Boolean(
    headerValue(event?.headers, 'x-slack-signature')
    || headerValue(event?.headers, 'x-slack-request-timestamp'),
  );
}

export function verifySlackRequest(event, signingSecret, nowMs = Date.now()) {
  const body = bodyBytes(event);
  const signature = headerValue(event?.headers, 'x-slack-signature');
  const timestamp = headerValue(event?.headers, 'x-slack-request-timestamp');

  if (!signature || !timestamp || !SLACK_SIGNATURE.test(signature) || !/^\d+$/.test(timestamp)) {
    return { ok: false, body };
  }
  if (Math.abs(nowMs / 1000 - Number(timestamp)) > MAX_TIMESTAMP_SKEW_SECONDS) {
    return { ok: false, body };
  }
  if (typeof signingSecret !== 'string' || signingSecret.length === 0) {
    return { ok: false, body };
  }

  const signed = Buffer.concat([Buffer.from(`v0:${timestamp}:`, 'utf8'), body]);
  const expected = `v0=${crypto.createHmac('sha256', signingSecret).update(signed).digest('hex')}`;
  const expectedBytes = Buffer.from(expected, 'utf8');
  const signatureBytes = Buffer.from(signature, 'utf8');
  const ok = expectedBytes.length === signatureBytes.length && crypto.timingSafeEqual(expectedBytes, signatureBytes);
  return { ok, body };
}

export function parseFormBody(body) {
  return Object.fromEntries(new URLSearchParams(body.toString('utf8')));
}

export function slackAckResponse() {
  return { statusCode: 200, headers: {}, body: '' };
}

export function slackCommandResponse(text) {
  return {
    statusCode: 200,
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ response_type: 'ephemeral', text }),
  };
}

export async function postSlackResponseUrl(responseUrl, text) {
  if (!responseUrl) throw new Error('Slack response_url is required');
  const response = await fetch(responseUrl, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({
      response_type: 'ephemeral',
      text,
    }),
  });
  if (!response.ok) {
    throw new Error(`posting the Slack response failed with HTTP ${response.status}`);
  }
}

export function isSlackAuthorized(command, allowedUsers, allowedTeams) {
  const userId = command?.user_id;
  if (!userId || !allowedUsers.has(userId)) return false;
  if (allowedTeams.size > 0 && !allowedTeams.has(command?.team_id)) return false;
  return true;
}
