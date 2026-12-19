import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import test from 'node:test';

import { verifyDiscordRequest } from '../modules/power-control/src/discord.mjs';
import { postSlackResponseUrl, verifySlackRequest } from '../modules/power-control/src/slack.mjs';
import { handleEvent, loadConfig, performPowerTask } from '../modules/power-control/src/index.mjs';
import { signedLambdaInvokeRequest } from '../modules/power-control/src/lambda-invoke.mjs';

const { privateKey, publicKey } = crypto.generateKeyPairSync('ed25519');
const publicDer = publicKey.export({ format: 'der', type: 'spki' });
const PUBLIC_KEY_HEX = publicDer.subarray(publicDer.length - 32).toString('hex');
const TIMESTAMP = '1700000000';
const NOW_MS = Number(TIMESTAMP) * 1000;

function sign(body, timestamp = TIMESTAMP) {
  return crypto.sign(
    null,
    Buffer.concat([Buffer.from(timestamp, 'utf8'), Buffer.from(body, 'utf8')]),
    privateKey,
  ).toString('hex');
}

function signedEvent(body, timestamp = TIMESTAMP) {
  return {
    headers: {
      'x-signature-ed25519': sign(body, timestamp),
      'x-signature-timestamp': timestamp,
    },
    body,
    isBase64Encoded: false,
  };
}

function makeConfig(services = { main: { name: 'devin-bridge-main' } }) {
  return {
    publicKey: PUBLIC_KEY_HEX,
    cluster: 'cluster-arn',
    services,
    allowedUsers: new Set(['111']),
    allowedGuilds: new Set(['222']),
  };
}

function fakeOperations() {
  const calls = [];
  return {
    calls,
    async describe(serviceNames) {
      calls.push(['describe', serviceNames]);
      return {
        services: serviceNames.map((serviceName) => ({
          serviceName,
          desiredCount: 1,
          runningCount: 1,
          pendingCount: 0,
          status: 'ACTIVE',
        })),
        failures: [],
      };
    },
    async update(serviceName, desiredCount) {
      calls.push(['update', serviceName, desiredCount]);
    },
  };
}

function powerInteraction(action, bot = null, userId = '111', guildId = '222') {
  const subcommand = { type: 1, name: action, options: [] };
  if (bot) subcommand.options.push({ type: 3, name: 'bot', value: bot });
  return {
    type: 2,
    application_id: 'app-1',
    token: 'interaction-token',
    guild_id: guildId,
    member: { user: { id: userId } },
    data: {
      name: 'power',
      options: [subcommand],
    },
  };
}

function componentInteraction(customId, componentType = 2, values = []) {
  return {
    type: 3,
    application_id: 'app-1',
    token: 'interaction-token',
    guild_id: '222',
    member: { user: { id: '111' } },
    data: {
      custom_id: customId,
      component_type: componentType,
      ...(values.length > 0 ? { values } : {}),
    },
  };
}

const SLACK_SIGNING_SECRET = 'test-slack-signing-secret';
const SLACK_SECRET_ARN = 'arn:aws:secretsmanager:us-east-1:123456789012:secret:power-slack';

function slackSignature(body, timestamp = TIMESTAMP) {
  const signed = Buffer.concat([Buffer.from(`v0:${timestamp}:`, 'utf8'), Buffer.from(body, 'utf8')]);
  return `v0=${crypto.createHmac('sha256', SLACK_SIGNING_SECRET).update(signed).digest('hex')}`;
}

function slackCommandFields(text = 'status', userId = 'U123', teamId = 'T123') {
  return {
    command: '/power',
    text,
    user_id: userId,
    team_id: teamId,
    response_url: 'https://hooks.slack.test/commands/response',
  };
}

function signedSlackEvent(fields, timestamp = TIMESTAMP) {
  const body = new URLSearchParams(fields).toString();
  return {
    headers: {
      'x-slack-signature': slackSignature(body, timestamp),
      'x-slack-request-timestamp': timestamp,
    },
    body,
    isBase64Encoded: false,
  };
}

function makeSlackConfig(services = { main: { name: 'devin-bridge-main' } }, includeSecret = true) {
  return {
    ...makeConfig(services),
    slack: {
      ...(includeSecret ? { signingSecret: SLACK_SIGNING_SECRET } : { signingSecretArn: SLACK_SECRET_ARN }),
      allowedUsers: new Set(['U123']),
      allowedTeams: new Set(['T123']),
    },
  };
}

async function invoke(interaction, config = makeConfig(), operations = fakeOperations()) {
  const body = JSON.stringify(interaction);
  const response = await handleEvent(signedEvent(body), config, operations, NOW_MS);
  return { response, payload: JSON.parse(response.body), operations };
}

test('verifies a valid Discord Ed25519 signature over timestamp and exact raw body', () => {
  const body = '{"type":1}';
  const result = verifyDiscordRequest(signedEvent(body), PUBLIC_KEY_HEX, NOW_MS);
  assert.equal(result.ok, true);
  assert.equal(result.body.toString('utf8'), body);
});

test('rejects a changed body, a bad signature and a stale timestamp', () => {
  const body = '{"type":1}';
  const signed = signedEvent(body);
  assert.equal(verifyDiscordRequest({ ...signed, body: '{"type":2}' }, PUBLIC_KEY_HEX, NOW_MS).ok, false);
  assert.equal(verifyDiscordRequest({ ...signed, headers: { ...signed.headers, 'x-signature-ed25519': '0'.repeat(128) } }, PUBLIC_KEY_HEX, NOW_MS).ok, false);
  assert.equal(verifyDiscordRequest(signedEvent(body, '1699990000'), PUBLIC_KEY_HEX, NOW_MS).ok, false);
});

test('answers a signed Discord PING without authorization or AWS calls', async () => {
  const operations = fakeOperations();
  const { response, payload } = await invoke({ type: 1 }, makeConfig(), operations);
  assert.equal(response.statusCode, 200);
  assert.deepEqual(payload, { type: 1 });
  assert.deepEqual(operations.calls, []);
});

test('rejects an unsigned request before parsing JSON', async () => {
  const response = await handleEvent({ headers: {}, body: '{', isBase64Encoded: false }, makeConfig(), fakeOperations(), NOW_MS);
  assert.equal(response.statusCode, 401);
});

test('rejects users and guilds outside the allow-lists without AWS calls', async () => {
  for (const interaction of [
    powerInteraction('status', null, '999', '222'),
    powerInteraction('status', null, '111', '999'),
  ]) {
    const operations = fakeOperations();
    const { payload } = await invoke(interaction, makeConfig(), operations);
    assert.equal(payload.data.content, 'You are not allowed to use this command.');
    assert.equal(payload.data.flags, 64);
    assert.deepEqual(operations.calls, []);
  }
});

test('/power off sets desiredCount to 0 for the selected bot', async () => {
  const operations = fakeOperations();
  const config = makeConfig({ main: { name: 'svc-main' }, other: { name: 'svc-other' } });
  const { payload } = await invoke(powerInteraction('off', 'main'), config, operations);
  assert.deepEqual(operations.calls, [['update', 'svc-main', 0]]);
  assert.match(payload.data.content, /desiredCount=0/);
});

test('/power on sets desiredCount to 1 and defaults to the only bot', async () => {
  const operations = fakeOperations();
  const { payload } = await invoke(powerInteraction('on'), makeConfig(), operations);
  assert.deepEqual(operations.calls, [['update', 'devin-bridge-main', 1]]);
  assert.match(payload.data.content, /desiredCount=1/);
});

test('/power status with several bots and no bot option reports all of them', async () => {
  const operations = fakeOperations();
  const config = makeConfig({ main: { name: 'svc-main' }, other: { name: 'svc-other' } });
  const { payload } = await invoke(powerInteraction('status'), config, operations);
  assert.deepEqual(operations.calls, [['describe', ['svc-main', 'svc-other']]]);
  assert.match(payload.data.content, /`main`: desired=1 running=1 pending=0 status=ACTIVE/);
  assert.match(payload.data.content, /`other`: desired=1 running=1 pending=0 status=ACTIVE/);
});

test('/power on with several bots requires an explicit bot option', async () => {
  const operations = fakeOperations();
  const config = makeConfig({ main: { name: 'svc-main' }, other: { name: 'svc-other' } });
  const { payload } = await invoke(powerInteraction('on'), config, operations);
  assert.match(payload.data.content, /Specify the `bot` option/);
  assert.deepEqual(operations.calls, []);
});


test('prototype property names are rejected as unknown bots without AWS calls', async () => {
  const operations = fakeOperations();
  const { payload } = await invoke(powerInteraction('off', 'constructor'), makeConfig(), operations);
  assert.match(payload.data.content, /Unknown bot/);
  assert.deepEqual(operations.calls, []);
});

test('/power status for one bot includes on, off and refresh buttons', async () => {
  const { payload } = await invoke(powerInteraction('status'));
  assert.equal(payload.type, 4);
  assert.equal(payload.data.flags, 64);
  const buttons = payload.data.components?.[0]?.components;
  assert.deepEqual(buttons?.map((button) => [button.label, button.custom_id, button.style]), [
    ['Turn on', 'power:on:main', 3],
    ['Turn off', 'power:off:main', 4],
    ['Refresh', 'power:status:main', 2],
  ]);
});

test('/power status for several bots includes a bot selector', async () => {
  const config = makeConfig({ main: { name: 'svc-main' }, other: { name: 'svc-other' } });
  const { payload } = await invoke(powerInteraction('status'), config);
  const select = payload.data.components?.[0]?.components?.[0];
  assert.equal(select.type, 3);
  assert.equal(select.custom_id, 'power:select');
  assert.deepEqual(select.options.map((option) => option.value), ['main', 'other']);
});

test('selecting a bot updates the message and shows its power buttons', async () => {
  const operations = fakeOperations();
  const config = makeConfig({ main: { name: 'svc-main' }, other: { name: 'svc-other' } });
  const { payload } = await invoke(componentInteraction('power:select', 3, ['other']), config, operations);
  assert.equal(payload.type, 7);
  assert.deepEqual(operations.calls, [['describe', ['svc-other']]]);
  assert.match(payload.data.content, /`other`: desired=1/);
  assert.deepEqual(payload.data.components[0].components.map((button) => button.custom_id), [
    'power:on:other',
    'power:off:other',
    'power:status:other',
  ]);
});

test('clicking turn off updates ECS and edits the component message', async () => {
  const operations = fakeOperations();
  const { payload } = await invoke(componentInteraction('power:off:main'), makeConfig(), operations);
  assert.equal(payload.type, 7);
  assert.deepEqual(operations.calls, [['update', 'devin-bridge-main', 0]]);
  assert.match(payload.data.content, /desiredCount=0/);
  assert.deepEqual(payload.data.components[0].components.map((button) => button.custom_id), [
    'power:on:main',
    'power:off:main',
    'power:status:main',
  ]);
});

test('unknown components and unknown bots do not call AWS', async () => {
  for (const interaction of [
    componentInteraction('power:off:missing'),
    componentInteraction('power:off:constructor'),
    componentInteraction('unrelated'),
    componentInteraction('power:select', 3, ['missing']),
  ]) {
    const operations = fakeOperations();
    const { payload } = await invoke(interaction, makeConfig(), operations);
    assert.equal(payload.type, 4);
    assert.deepEqual(operations.calls, []);
  }
});

test('a valid slash command defers and schedules the power task', async () => {
  const operations = fakeOperations();
  const interaction = powerInteraction('status');
  const body = JSON.stringify(interaction);
  let scheduled;
  const response = await handleEvent(signedEvent(body), makeConfig(), operations, NOW_MS, async (value) => {
    scheduled = value;
  });
  const payload = JSON.parse(response.body);
  assert.equal(payload.type, 5);
  assert.equal(payload.data.flags, 64);
  assert.deepEqual(scheduled, { interaction });
  assert.deepEqual(operations.calls, []);
});

test('a valid component interaction defers the message update and schedules the power task', async () => {
  const operations = fakeOperations();
  const interaction = componentInteraction('power:status:main');
  const body = JSON.stringify(interaction);
  let scheduled;
  const response = await handleEvent(signedEvent(body), makeConfig(), operations, NOW_MS, async (value) => {
    scheduled = value;
  });
  const payload = JSON.parse(response.body);
  assert.equal(payload.type, 6);
  assert.deepEqual(scheduled, { interaction });
  assert.deepEqual(operations.calls, []);
});

test('an async power task executes ECS work and edits the original interaction response', async () => {
  const operations = fakeOperations();
  const edits = [];
  await performPowerTask(
    { interaction: powerInteraction('status') },
    makeConfig(),
    operations,
    async (applicationId, token, content, components) => {
      edits.push({ applicationId, token, content, components });
    },
  );
  assert.deepEqual(operations.calls, [['describe', ['devin-bridge-main']]]);
  assert.equal(edits.length, 1);
  assert.equal(edits[0].applicationId, 'app-1');
  assert.equal(edits[0].token, 'interaction-token');
  assert.match(edits[0].content, /`main`: desired=1 running=1 pending=0 status=ACTIVE/);
  assert.deepEqual(edits[0].components[0].components.map((button) => button.custom_id), [
    'power:on:main',
    'power:off:main',
    'power:status:main',
  ]);
});

test('an async power task reports AWS failure in the original interaction response', async () => {
  const operations = {
    async describe() { throw new Error('boom'); },
    async update() { throw new Error('boom'); },
  };
  const edits = [];
  await performPowerTask(
    { interaction: powerInteraction('status') },
    makeConfig(),
    operations,
    async (applicationId, token, content, components) => {
      edits.push({ applicationId, token, content, components });
    },
  );
  assert.equal(edits.length, 1);
  assert.match(edits[0].content, /AWS operation failed/);
  assert.equal(edits[0].components[0].components.length, 3);
});

test('verifies a valid Slack HMAC signature over the timestamp and exact raw body', () => {
  const fields = slackCommandFields('status');
  const event = signedSlackEvent(fields);
  const result = verifySlackRequest(event, SLACK_SIGNING_SECRET, NOW_MS);
  assert.equal(result.ok, true);
  assert.equal(result.body.toString('utf8'), event.body);
});

test('rejects a changed Slack body, a bad signature and a stale timestamp', () => {
  const fields = slackCommandFields('status');
  const signed = signedSlackEvent(fields);
  assert.equal(verifySlackRequest({ ...signed, body: `${signed.body}&x=1` }, SLACK_SIGNING_SECRET, NOW_MS).ok, false);
  assert.equal(verifySlackRequest({ ...signed, headers: { ...signed.headers, 'x-slack-signature': `v0=${'0'.repeat(64)}` } }, SLACK_SIGNING_SECRET, NOW_MS).ok, false);
  assert.equal(verifySlackRequest(signedSlackEvent(fields, '1699990000'), SLACK_SIGNING_SECRET, NOW_MS).ok, false);
});

test('a signed Slack power command reads the signing secret, defers and schedules the task', async () => {
  const operations = fakeOperations();
  const fields = slackCommandFields('status');
  let scheduled;
  const secretReads = [];
  const response = await handleEvent(
    signedSlackEvent(fields),
    makeSlackConfig(undefined, false),
    operations,
    NOW_MS,
    async (value) => { scheduled = value; },
    async (secretArn) => {
      secretReads.push(secretArn);
      return SLACK_SIGNING_SECRET;
    },
  );
  assert.deepEqual(secretReads, [SLACK_SECRET_ARN]);
  assert.equal(response.statusCode, 200);
  assert.equal(response.body, '');
  assert.deepEqual(scheduled, { slackCommand: fields });
  assert.deepEqual(operations.calls, []);
});

test('a signed Slack power command rejects users and teams outside the allow-lists without AWS calls', async () => {
  for (const fields of [
    slackCommandFields('status', 'U999', 'T123'),
    slackCommandFields('status', 'U123', 'T999'),
  ]) {
    const operations = fakeOperations();
    const response = await handleEvent(signedSlackEvent(fields), makeSlackConfig(), operations, NOW_MS);
    const payload = JSON.parse(response.body);
    assert.equal(payload.text, 'You are not allowed to use this command.');
    assert.deepEqual(operations.calls, []);
  }
});

test('an async Slack power task updates ECS and posts the delayed slash response', async () => {
  const operations = fakeOperations();
  const posts = [];
  const fields = slackCommandFields('off main');
  await performPowerTask(
    { slackCommand: fields },
    makeSlackConfig(),
    operations,
    undefined,
    async (responseUrl, text) => {
      posts.push({ responseUrl, text });
    },
  );
  assert.deepEqual(operations.calls, [['update', 'devin-bridge-main', 0]]);
  assert.equal(posts.length, 1);
  assert.equal(posts[0].responseUrl, fields.response_url);
  assert.match(posts[0].text, /desiredCount=0/);
});

test('Slack /power supports an optional positional or named bot and rejects bad usage', async () => {
  const services = { main: { name: 'svc-main' }, other: { name: 'svc-other' } };
  for (const [text, expectedCalls] of [
    ['off other', [['update', 'svc-other', 0]]],
    ['on bot=main', [['update', 'svc-main', 1]]],
  ]) {
    const operations = fakeOperations();
    const response = await handleEvent(signedSlackEvent(slackCommandFields(text)), makeSlackConfig(services), operations, NOW_MS);
    assert.equal(response.statusCode, 200);
    assert.deepEqual(operations.calls, expectedCalls);
  }

  for (const text of ['', 'restart', 'off missing', 'off constructor', 'off main extra']) {
    const operations = fakeOperations();
    const response = await handleEvent(signedSlackEvent(slackCommandFields(text)), makeSlackConfig(services), operations, NOW_MS);
    assert.equal(response.statusCode, 200);
    assert.deepEqual(operations.calls, []);
  }
});

test('an async Slack power task reports AWS failure in the delayed slash response', async () => {
  const operations = {
    async describe() { throw new Error('boom'); },
    async update() { throw new Error('boom'); },
  };
  const posts = [];
  await performPowerTask(
    { slackCommand: slackCommandFields('status') },
    makeSlackConfig(),
    operations,
    undefined,
    async (responseUrl, text) => {
      posts.push({ responseUrl, text });
    },
  );
  assert.equal(posts.length, 1);
  assert.match(posts[0].text, /AWS operation failed/);
});

test('the delayed Slack response uses response_url with an ephemeral JSON message', async () => {
  const originalFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options });
    return { ok: true, status: 200 };
  };
  try {
    await postSlackResponseUrl('https://hooks.slack.test/commands/response', 'done');
  } finally {
    globalThis.fetch = originalFetch;
  }
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, 'https://hooks.slack.test/commands/response');
  assert.equal(calls[0].options.method, 'POST');
  assert.deepEqual(JSON.parse(calls[0].options.body), {
    response_type: 'ephemeral',
    text: 'done',
  });
});

test('loadConfig supports Slack-only control and still fails closed without either platform', () => {
  const env = {
    ECS_CLUSTER: 'cluster-arn',
    SERVICES_JSON: '{"main":{"name":"svc-main"}}',
    SLACK_SIGNING_SECRET_ARN: SLACK_SECRET_ARN,
    SLACK_ALLOWED_USER_IDS: 'U123',
    SLACK_ALLOWED_TEAM_IDS: 'T123',
  };
  const config = loadConfig(env);
  assert.equal(config.publicKey, '');
  assert.equal(config.slack.signingSecretArn, SLACK_SECRET_ARN);
  assert.deepEqual([...config.slack.allowedUsers], ['U123']);
  assert.throws(() => loadConfig({ ...env, SLACK_SIGNING_SECRET_ARN: '' }), /configure DISCORD_PUBLIC_KEY/);
  assert.throws(() => loadConfig({ ...env, SLACK_ALLOWED_USER_IDS: '' }), /SLACK_ALLOWED_USER_IDS must not be empty/);
  assert.throws(() => loadConfig({ ...env, SLACK_ALLOWED_TEAM_IDS: 'C123' }), /Slack team IDs/);
});

test('the asynchronous Lambda invoke request uses a valid SigV4 signature', () => {
  const payload = '{"powerTask":{"interaction":{"type":2}}}';
  const { options, body } = signedLambdaInvokeRequest({
    functionName: 'test-function',
    payload,
    now: new Date('2015-08-30T12:36:00Z'),
    env: {
      AWS_REGION: 'us-east-2',
      AWS_ACCESS_KEY_ID: 'AKIDEXAMPLE',
      AWS_SECRET_ACCESS_KEY: 'wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY',
      AWS_SESSION_TOKEN: 'session-token',
    },
  });
  assert.equal(options.hostname, 'lambda.us-east-2.amazonaws.com');
  assert.equal(options.path, '/2015-03-31/functions/test-function/invocations');
  assert.equal(options.method, 'POST');
  assert.equal(options.timeout, 2000);
  assert.equal(
    options.headers.authorization,
    'AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-2/lambda/aws4_request, SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date;x-amz-invocation-type;x-amz-security-token, Signature=6e83e2de3950b80b9e7616aa5ba712348af7c3d69bdf7e9e174998105f384492', // gitleaks:allow
  );
  assert.equal(body.toString('utf8'), payload);
});

test('loadConfig fails closed on a bad public key or empty user allow-list', () => {
  const env = {
    DISCORD_PUBLIC_KEY: PUBLIC_KEY_HEX,
    ECS_CLUSTER: 'cluster-arn',
    SERVICES_JSON: '{"main":{"name":"svc-main"}}',
    ALLOWED_USER_IDS: '111',
    ALLOWED_GUILD_IDS: '222',
  };
  assert.equal(loadConfig(env).services.main.name, 'svc-main');
  assert.throws(() => loadConfig({ ...env, DISCORD_PUBLIC_KEY: 'bad' }), /64-character hex/);
  assert.throws(() => loadConfig({ ...env, ALLOWED_USER_IDS: '' }), /must not be empty/);
});
