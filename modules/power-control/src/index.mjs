import {
  editOriginalInteractionResponse,
  interactionDeferred,
  interactionDeferredUpdate,
  interactionMessage,
  interactionUpdate,
  interactionUserId,
  isAuthorized,
  jsonResponse,
  verifyDiscordRequest,
} from './discord.mjs';
import { invokeLambdaAsync } from './lambda-invoke.mjs';
import {
  executePowerCommand,
  parsePowerCommand,
  parsePowerComponent,
  parseSlackPowerCommand,
  powerComponents,
} from './power.mjs';
import {
  hasSlackHeaders,
  isSlackAuthorized,
  parseFormBody,
  postSlackResponseUrl,
  slackAckResponse,
  slackCommandResponse,
  verifySlackRequest,
} from './slack.mjs';

const PUBLIC_KEY_HEX = /^[0-9a-f]{64}$/i;
const BOT_KEY = /^[a-z0-9-]{1,20}$/;
const DISCORD_ID = /^\d+$/;
const SLACK_USER_ID = /^[UW][A-Z0-9]+$/;
const SLACK_TEAM_ID = /^T[A-Z0-9]+$/;

function idSet(value, name) {
  const ids = new Set((value ?? '').split(',').map((id) => id.trim()).filter(Boolean));
  if ([...ids].some((id) => !DISCORD_ID.test(id))) {
    throw new Error(`${name} must contain numeric Discord IDs`);
  }
  return ids;
}

function slackIdSet(value, name, pattern, description) {
  const ids = new Set((value ?? '').split(',').map((id) => id.trim()).filter(Boolean));
  if ([...ids].some((id) => !pattern.test(id))) {
    throw new Error(`${name} must contain ${description}`);
  }
  return ids;
}

export function loadConfig(env) {
  const publicKey = env.DISCORD_PUBLIC_KEY ?? '';
  const discordEnabled = publicKey !== '';
  if (discordEnabled && !PUBLIC_KEY_HEX.test(publicKey)) {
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
  if (discordEnabled && allowedUsers.size === 0) throw new Error('ALLOWED_USER_IDS must not be empty');

  const slackSigningSecretArn = env.SLACK_SIGNING_SECRET_ARN ?? '';
  const slackEnabled = slackSigningSecretArn !== '';
  const slackAllowedUsers = slackIdSet(
    env.SLACK_ALLOWED_USER_IDS,
    'SLACK_ALLOWED_USER_IDS',
    SLACK_USER_ID,
    'Slack member IDs beginning with U or W',
  );
  if (slackEnabled && slackAllowedUsers.size === 0) {
    throw new Error('SLACK_ALLOWED_USER_IDS must not be empty when Slack control is enabled');
  }
  if (!discordEnabled && !slackEnabled) {
    throw new Error('configure DISCORD_PUBLIC_KEY, SLACK_SIGNING_SECRET_ARN, or both');
  }

  return {
    publicKey,
    cluster,
    services,
    allowedUsers,
    allowedGuilds: idSet(env.ALLOWED_GUILD_IDS, 'ALLOWED_GUILD_IDS'),
    slack: {
      signingSecretArn: slackSigningSecretArn,
      allowedUsers: slackAllowedUsers,
      allowedTeams: slackIdSet(
        env.SLACK_ALLOWED_TEAM_IDS,
        'SLACK_ALLOWED_TEAM_IDS',
        SLACK_TEAM_ID,
        'Slack team IDs beginning with T',
      ),
    },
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

function parseInteractionCommand(interaction, services) {
  return interaction.type === 2
    ? parsePowerCommand(interaction, services)
    : parsePowerComponent(interaction, services);
}

async function schedulePowerTask(task) {
  const functionName = process.env.AWS_LAMBDA_FUNCTION_NAME;
  if (!functionName) throw new Error('AWS_LAMBDA_FUNCTION_NAME is required');
  await invokeLambdaAsync({
    functionName,
    payload: JSON.stringify({ powerTask: task }),
  });
}

const SLACK_SIGNING_SECRET_CACHE_MS = 5 * 60 * 1000;
let slackSigningSecretCache;

async function readSlackSigningSecret(secretArn) {
  if (slackSigningSecretCache?.arn !== secretArn || slackSigningSecretCache.expiresAt <= Date.now()) {
    const promise = (async () => {
      const {
        GetSecretValueCommand,
        SecretsManagerClient,
      } = await import('@aws-sdk/client-secrets-manager');
      const client = new SecretsManagerClient({});
      const response = await client.send(new GetSecretValueCommand({ SecretId: secretArn }));
      if (typeof response.SecretString !== 'string' || response.SecretString.length === 0) {
        throw new Error('the Slack signing secret is empty or not a string secret');
      }
      return response.SecretString;
    })();
    slackSigningSecretCache = { arn: secretArn, promise, expiresAt: Date.now() + SLACK_SIGNING_SECRET_CACHE_MS };
    promise.catch(() => {
      if (slackSigningSecretCache?.promise === promise) slackSigningSecretCache = undefined;
    });
  }
  return slackSigningSecretCache.promise;
}

async function performDiscordPowerTask(task, config, operations, editResponse) {
  const interaction = task?.interaction;
  if (!interaction) throw new Error('powerTask.interaction is required');
  const { application_id: applicationId, token } = interaction;
  if (!applicationId || !token) throw new Error('interaction application_id and token are required');

  const finish = async (content, components = undefined) => {
    await editResponse(applicationId, token, content, components);
    return { content, components };
  };

  if (!isAuthorized(interaction, config.allowedUsers, config.allowedGuilds)) {
    return finish('You are not allowed to use this command.');
  }
  const command = parseInteractionCommand(interaction, config.services);
  if (command.error) return finish(command.error);

  console.log(`power command user=${interactionUserId(interaction)} action=${command.action} targets=${command.targets.join(',')}`);
  const components = powerComponents(config.services, command.targets);
  let result;
  try {
    result = await executePowerCommand(command, config.services, operations);
  } catch (error) {
    console.error('power command failed:', error);
    return finish('AWS operation failed. Check the power-control Lambda logs.', components);
  }
  return finish(result.content, components);
}

async function performSlackPowerTask(task, config, operations, postResponse) {
  const slackCommand = task?.slackCommand;
  if (!slackCommand) throw new Error('powerTask.slackCommand is required');
  const responseUrl = slackCommand.response_url;
  if (!responseUrl) throw new Error('Slack response_url is required');

  const finish = async (content) => {
    await postResponse(responseUrl, content);
    return { content };
  };

  const slack = config.slack ?? {};
  if (!isSlackAuthorized(slackCommand, slack.allowedUsers ?? new Set(), slack.allowedTeams ?? new Set())) {
    return finish('You are not allowed to use this command.');
  }
  const command = parseSlackPowerCommand(slackCommand, config.services);
  if (command.error) return finish(command.error);

  console.log(`slack power command user=${slackCommand.user_id} action=${command.action} targets=${command.targets.join(',')}`);
  let result;
  try {
    result = await executePowerCommand(command, config.services, operations);
  } catch (error) {
    console.error('slack power command failed:', error);
    return finish('AWS operation failed. Check the power-control Lambda logs.');
  }
  return finish(result.content);
}

export async function performPowerTask(
  task,
  config,
  operations,
  editResponse = editOriginalInteractionResponse,
  postSlackResponse = postSlackResponseUrl,
) {
  if (task?.slackCommand) {
    return performSlackPowerTask(task, config, operations, postSlackResponse);
  }
  return performDiscordPowerTask(task, config, operations, editResponse);
}

async function handleDiscordEvent(event, config, operations, nowMs, schedule) {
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

  const command = parseInteractionCommand(interaction, config.services);
  if (command.error) {
    return interactionMessage(command.error);
  }

  if (schedule) {
    if (!interaction.application_id || !interaction.token) {
      return interactionMessage('This interaction cannot be deferred.');
    }
    try {
      await schedule({ interaction });
    } catch (error) {
      console.error('power command scheduling failed:', error);
      return interactionMessage('Could not schedule the AWS operation. Check the power-control Lambda logs.');
    }
    console.log(`power command accepted user=${interactionUserId(interaction)} action=${command.action} targets=${command.targets.join(',')}`);
    return interaction.type === 2 ? interactionDeferred(true) : interactionDeferredUpdate();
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

async function handleSlackEvent(event, config, operations, nowMs, schedule, readSecret) {
  const slack = config.slack ?? {};
  const slackEnabled = Boolean(slack.signingSecretArn || slack.signingSecret);
  if (!slackEnabled) {
    return jsonResponse(401, { message: 'invalid request signature' });
  }

  let signingSecret = slack.signingSecret;
  if (!signingSecret) {
    try {
      signingSecret = await readSecret(slack.signingSecretArn);
    } catch (error) {
      console.error('reading the Slack signing secret failed:', error);
      return jsonResponse(500, { message: 'power control is not configured correctly' });
    }
  }

  const verification = verifySlackRequest(event, signingSecret, nowMs);
  if (!verification.ok) {
    console.warn('invalid Slack request signature');
    return jsonResponse(401, { message: 'invalid request signature' });
  }

  const slackCommand = parseFormBody(verification.body);
  if (!isSlackAuthorized(slackCommand, slack.allowedUsers ?? new Set(), slack.allowedTeams ?? new Set())) {
    return slackCommandResponse('You are not allowed to use this command.');
  }

  const command = parseSlackPowerCommand(slackCommand, config.services);
  if (command.error) return slackCommandResponse(command.error);

  if (schedule) {
    if (!slackCommand.response_url) {
      return slackCommandResponse('This Slack command cannot be deferred because it has no response URL.');
    }
    try {
      await schedule({ slackCommand });
    } catch (error) {
      console.error('slack power command scheduling failed:', error);
      return slackCommandResponse('Could not schedule the AWS operation. Check the power-control Lambda logs.');
    }
    console.log(`slack power command accepted user=${slackCommand.user_id} action=${command.action} targets=${command.targets.join(',')}`);
    return slackAckResponse();
  }

  try {
    console.log(`slack power command user=${slackCommand.user_id} action=${command.action} targets=${command.targets.join(',')}`);
    const result = await executePowerCommand(command, config.services, operations);
    return slackCommandResponse(result.content);
  } catch (error) {
    console.error('slack power command failed:', error);
    return slackCommandResponse('AWS operation failed. Check the power-control Lambda logs.');
  }
}

export async function handleEvent(
  event,
  config,
  operations,
  nowMs = Date.now(),
  schedule = null,
  readSecret = readSlackSigningSecret,
) {
  if (hasSlackHeaders(event)) {
    return handleSlackEvent(event, config, operations, nowMs, schedule, readSecret);
  }
  return handleDiscordEvent(event, config, operations, nowMs, schedule);
}

export async function handler(event) {
  const config = loadConfig(process.env);
  const operations = lazyAwsOperations(config);
  if (event?.powerTask) {
    await performPowerTask(event.powerTask, config, operations);
    return { ok: true };
  }
  return handleEvent(event, config, operations, Date.now(), schedulePowerTask);
}
