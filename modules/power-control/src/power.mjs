const ACTIONS = new Set(['on', 'off', 'status']);
const BUTTON_ID = /^power:(on|off|status):([a-z0-9-]{1,20})$/;

function availableBots(keys) {
  return keys.map((key) => `\`${key}\``).join(', ');
}

function hasService(services, key) {
  return Object.hasOwn(services, key);
}

export function parsePowerCommand(interaction, services) {
  if (interaction?.data?.name !== 'power') {
    return { error: 'Unsupported command.' };
  }

  const subcommand = (interaction.data.options ?? []).find((option) => option.type === 1);
  const action = subcommand?.name ?? '';
  if (!ACTIONS.has(action)) {
    return { error: 'Usage: `/power on|off|status`.' };
  }
  const options = new Map((subcommand.options ?? []).map((option) => [option.name, option.value]));
  return resolvePowerTargets(action, options.get('bot'), services);
}

function resolvePowerTargets(action, requested, services, missingText = 'Specify the `bot` option') {
  const keys = Object.keys(services).sort();
  if (keys.length === 0) {
    return { error: 'No ECS services are configured.' };
  }

  const requestedBot = typeof requested === 'string' ? requested.trim() : '';
  if (requestedBot) {
    if (!hasService(services, requestedBot)) {
      return { error: `Unknown bot. Available bots: ${availableBots(keys)}.` };
    }
    return { action, targets: [requestedBot] };
  }

  if (keys.length === 1 || action === 'status') {
    return { action, targets: keys };
  }
  return { error: `More than one bot exists. ${missingText}: ${availableBots(keys)}.` };
}

export function parseSlackPowerCommand(command, services) {
  if (command?.command !== '/power') {
    return { error: 'Unsupported command.' };
  }

  const tokens = (command.text ?? '').trim().split(/\s+/).filter(Boolean);
  if (tokens.length < 1 || tokens.length > 2) {
    return { error: 'Usage: `/power on|off|status [bot]`.' };
  }

  const action = tokens[0].toLowerCase();
  if (!ACTIONS.has(action)) {
    return { error: 'Usage: `/power on|off|status [bot]`.' };
  }

  const requestedBot = tokens[1]?.startsWith('bot=') ? tokens[1].slice(4) : tokens[1];
  return resolvePowerTargets(action, requestedBot, services, 'Specify the bot');
}

export function parsePowerComponent(interaction, services) {
  const data = interaction?.data ?? {};
  const keys = Object.keys(services).sort();
  if (keys.length === 0) return { error: 'No ECS services are configured.' };

  if (data.custom_id === 'power:select' && data.component_type === 3) {
    const key = Array.isArray(data.values) ? data.values[0] : '';
    if (!hasService(services, key)) return { error: `Unknown bot. Available bots: ${availableBots(keys)}.` };
    return { action: 'status', targets: [key], component: true };
  }

  const match = typeof data.custom_id === 'string' ? BUTTON_ID.exec(data.custom_id) : null;
  if (data.component_type !== 2 || !match) return { error: 'Unsupported component.' };
  const [, action, key] = match;
  if (!hasService(services, key)) return { error: `Unknown bot. Available bots: ${availableBots(keys)}.` };
  return { action, targets: [key], component: true };
}

function buttonRow(key) {
  const button = (action, label, style) => ({
    type: 2,
    style,
    label,
    custom_id: `power:${action}:${key}`,
  });
  return {
    type: 1,
    components: [
      button('on', 'Turn on', 3),
      button('off', 'Turn off', 4),
      button('status', 'Refresh', 2),
    ],
  };
}

function selectRow(keys) {
  return {
    type: 1,
    components: [{
      type: 3,
      custom_id: 'power:select',
      placeholder: 'Choose a bot',
      min_values: 1,
      max_values: 1,
      options: keys.map((key) => ({ label: key, value: key })),
    }],
  };
}

export function powerComponents(services, targets) {
  const keys = Object.keys(services).sort();
  if (targets.length === 1 && hasService(services, targets[0])) return [buttonRow(targets[0])];
  if (keys.length > 1 && keys.length <= 25) return [selectRow(keys)];
  return [];
}

export async function executePowerCommand(command, services, operations) {
  if (command.action === 'status') {
    const names = command.targets.map((key) => services[key].name);
    const result = await operations.describe(names);
    const byName = new Map((result.services ?? []).map((service) => [service.serviceName, service]));
    const lines = command.targets.map((key) => {
      const service = byName.get(services[key].name);
      if (!service) return `\`${key}\`: ECS did not return the service`;
      return `\`${key}\`: desired=${service.desiredCount} running=${service.runningCount} pending=${service.pendingCount} status=${service.status}`;
    });
    return { content: `Power status:\n${lines.join('\n')}` };
  }

  const desiredCount = command.action === 'on' ? 1 : 0;
  await Promise.all(command.targets.map((key) => operations.update(services[key].name, desiredCount)));
  const targets = command.targets.map((key) => `\`${key}\``).join(', ');
  const consequence = desiredCount === 1
    ? 'ECS is starting the task.'
    : 'ECS will stop the running task.';
  return { content: `Power ${command.action} requested for ${targets}: desiredCount=${desiredCount}. ${consequence}` };
}
