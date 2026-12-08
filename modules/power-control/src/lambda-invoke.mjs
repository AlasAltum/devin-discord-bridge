import crypto from 'node:crypto';
import https from 'node:https';

function sha256(value) {
  return crypto.createHash('sha256').update(value).digest('hex');
}

function hmac(key, value) {
  return crypto.createHmac('sha256', key).update(value).digest();
}

function headerValue(value) {
  return String(value).trim().replace(/\s+/g, ' ');
}

function requestNow(now) {
  const amzDate = now.toISOString().replace(/[:-]|\.\d{3}/g, '');
  return { amzDate, dateStamp: amzDate.slice(0, 8) };
}

export function signedLambdaInvokeRequest({ functionName, payload, env = process.env, now = new Date() }) {
  const region = env.AWS_REGION ?? env.AWS_DEFAULT_REGION;
  const accessKey = env.AWS_ACCESS_KEY_ID;
  const secretKey = env.AWS_SECRET_ACCESS_KEY;
  const sessionToken = env.AWS_SESSION_TOKEN;
  if (!functionName) throw new Error('functionName is required');
  if (!region || !accessKey || !secretKey || !sessionToken) {
    throw new Error('Lambda execution AWS credentials are required');
  }

  const body = Buffer.isBuffer(payload) ? payload : Buffer.from(payload ?? '', 'utf8');
  const host = `lambda.${region}.amazonaws.com`;
  const path = `/2015-03-31/functions/${encodeURIComponent(functionName)}/invocations`;
  const payloadHash = sha256(body);
  const { amzDate, dateStamp } = requestNow(now);
  const signedInput = {
    'content-type': 'application/json',
    host,
    'x-amz-content-sha256': payloadHash,
    'x-amz-date': amzDate,
    'x-amz-invocation-type': 'Event',
    'x-amz-security-token': sessionToken,
  };
  const signedNames = Object.keys(signedInput).sort();
  const canonicalHeaders = signedNames.map((name) => `${name}:${headerValue(signedInput[name])}\n`).join('');
  const signedHeaders = signedNames.join(';');
  const canonicalRequest = [
    'POST',
    path,
    '',
    canonicalHeaders,
    signedHeaders,
    payloadHash,
  ].join('\n');
  const credentialScope = `${dateStamp}/${region}/lambda/aws4_request`;
  const stringToSign = [
    'AWS4-HMAC-SHA256',
    amzDate,
    credentialScope,
    sha256(canonicalRequest),
  ].join('\n');

  const dateKey = hmac(`AWS4${secretKey}`, dateStamp);
  const regionKey = hmac(dateKey, region);
  const serviceKey = hmac(regionKey, 'lambda');
  const signingKey = hmac(serviceKey, 'aws4_request');
  const signature = crypto.createHmac('sha256', signingKey).update(stringToSign).digest('hex');

  return {
    options: {
      hostname: host,
      path,
      method: 'POST',
      timeout: 2000,
      headers: {
        ...signedInput,
        authorization: `AWS4-HMAC-SHA256 Credential=${accessKey}/${credentialScope}, SignedHeaders=${signedHeaders}, Signature=${signature}`,
        'content-length': body.length,
      },
    },
    body,
  };
}

function sendHttpsRequest(options, body) {
  return new Promise((resolve, reject) => {
    const request = https.request(options, (response) => {
      let detail = '';
      response.on('data', (chunk) => {
        if (detail.length < 500) detail += chunk.toString('utf8');
      });
      response.on('end', () => {
        if (response.statusCode >= 200 && response.statusCode < 300) {
          resolve();
        } else {
          reject(new Error(`Lambda invoke failed with HTTP ${response.statusCode}${detail ? `: ${detail}` : ''}`));
        }
      });
    });
    request.on('timeout', () => request.destroy(new Error('Lambda invoke timed out')));
    request.on('error', reject);
    request.end(body);
  });
}

export async function invokeLambdaAsync(parameters, sendRequest = sendHttpsRequest) {
  const { options, body } = signedLambdaInvokeRequest(parameters);
  await sendRequest(options, body);
}
