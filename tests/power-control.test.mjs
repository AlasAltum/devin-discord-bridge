import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import test from 'node:test';

import { verifyDiscordRequest } from '../modules/power-control/src/discord.mjs';
import { handleEvent, loadConfig } from '../modules/power-control/src/index.mjs';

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
    guild_id: '222',
    member: { user: { id: '111' } },
    data: {
      custom_id: customId,
      component_type: componentType,
      ...(values.length > 0 ? { values } : {}),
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
    componentInteraction('unrelated'),
    componentInteraction('power:select', 3, ['missing']),
  ]) {
    const operations = fakeOperations();
    const { payload } = await invoke(interaction, makeConfig(), operations);
    assert.equal(payload.type, 4);
    assert.deepEqual(operations.calls, []);
  }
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
