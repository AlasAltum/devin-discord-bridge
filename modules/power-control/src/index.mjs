import {
  interactionMessage,
  interactionUpdate,
  interactionUserId,
  isAuthorized,
  jsonResponse,
  verifyDiscordRequest,
} from './discord.mjs';
import {
  executePowerCommand,
  parsePowerCommand,
  parsePowerComponent,
  powerComponents,
} from './power.mjs';

const PUBLIC_KEY_HEX = /^[0-9a-f]{64}$/i;
const BOT_KEY = /^[a-z0-9-]{1,20}$/;
const DISCORD_ID = /^\d+$/;

function idSet(value, name) {
  const ids = new Set((value ?? '').split(',').map((id) => id.trim()).filter(Boolean));
  if ([...ids].some((id) => !DISCORD_ID.test(id))) {
    throw new Error(`${name} must contain numeric Discord IDs`);
  }
  return ids;
}

export function loadConfig(env) {
  const publicKey = env.DISCORD_PUBLIC_KEY ?? '';
  if (!PUBLIC_KEY_HEX.test(publicKey)) {
    throw new Error('DISCORD_PUBLIC_KEY must be the 64-character hex public key of the control application');
  }

  const cluster = env.ECS_CLUSTER ?? '';
  if (!cluster) throw new Error('ECS_CLUSTER is required');

  let services;
  try {
    services = JSON.parse(env.SERVICES_JSON ?? '{}');
  } catch {
    throw new Error('SERVICES_JSON must be valid JSON');
  }
  if (!services || typeof services !== 'object' || Array.isArray(services) || Object.keys(services).length === 0) {
    throw new Error('SERVICES_JSON must configure at least one service');
  }
  for (const [key, service] of Object.entries(services)) {
    if (!BOT_KEY.test(key) || typeof service?.name !== 'string' || service.name.length === 0) {
      throw new Error('SERVICES_JSON has an invalid bot key or service name');
    }
  }

  const allowedUsers = idSet(env.ALLOWED_USER_IDS, 'ALLOWED_USER_IDS');
  if (allowedUsers.size === 0) throw new Error('ALLOWED_USER_IDS must not be empty');

  return {
    publicKey,
    cluster,
    services,
    allowedUsers,
    allowedGuilds: idSet(env.ALLOWED_GUILD_IDS, 'ALLOWED_GUILD_IDS'),
  };
}

async function awsOperations(config) {
  const {
    DescribeServicesCommand,
    ECSClient,
    UpdateServiceCommand,
  } = await import('@aws-sdk/client-ecs');
  const client = new ECSClient({});

  return {
    async describe(serviceNames) {
      const services = [];
      const failures = [];
      for (let index = 0; index < serviceNames.length; index += 10) {
        const response = await client.send(new DescribeServicesCommand({
          cluster: config.cluster,
          services: serviceNames.slice(index, index + 10),
        }));
        services.push(...(response.services ?? []));
        failures.push(...(response.failures ?? []));
      }
      return { services, failures };
    },

    async update(serviceName, desiredCount) {
      await client.send(new UpdateServiceCommand({
        cluster: config.cluster,
        service: serviceName,
        desiredCount,
      }));
    },
  };
}

function lazyAwsOperations(config) {
  let operationsPromise;
  const load = () => {
    operationsPromise ??= awsOperations(config);
    return operationsPromise;
  };
  return {
    describe: async (serviceNames) => (await load()).describe(serviceNames),
    update: async (serviceName, desiredCount) => (await load()).update(serviceName, desiredCount),
  };
}

export async function handleEvent(event, config, operations, nowMs = Date.now()) {
  const verification = verifyDiscordRequest(event, config.publicKey, nowMs);
  if (!verification.ok) {
    console.warn('invalid interaction signature');
    return jsonResponse(401, { message: 'invalid request signature' });
  }

  let interaction;
  try {
    interaction = JSON.parse(verification.body.toString('utf8'));
  } catch {
    return jsonResponse(400, { message: 'invalid interaction JSON' });
  }

  if (interaction?.type === 1) {
    return jsonResponse(200, { type: 1 });
  }
  if (interaction?.type !== 2 && interaction?.type !== 3) {
    return interactionMessage('Unsupported interaction type.');
  }
  if (!isAuthorized(interaction, config.allowedUsers, config.allowedGuilds)) {
    return interactionMessage('You are not allowed to use this command.');
  }

  const command = interaction.type === 2
    ? parsePowerCommand(interaction, config.services)
    : parsePowerComponent(interaction, config.services);
  if (command.error) {
    return interactionMessage(command.error);
  }

  try {
    console.log(`power command user=${interactionUserId(interaction)} action=${command.action} targets=${command.targets.join(',')}`);
    const result = await executePowerCommand(command, config.services, operations);
    const components = powerComponents(config.services, command.targets);
    return command.component
      ? interactionUpdate(result.content, components)
      : interactionMessage(result.content, true, components);
  } catch (error) {
    console.error('power command failed:', error);
    return interactionMessage('AWS operation failed. Check the power-control Lambda logs.');
  }
}

export async function handler(event) {
  const config = loadConfig(process.env);
  return handleEvent(event, config, lazyAwsOperations(config));
}
