const ACTIONS = new Set(['on', 'off', 'status']);
const BUTTON_ID = /^power:(on|off|status):([a-z0-9-]{1,20})$/;

function availableBots(keys) {
  return keys.map((key) => `\`${key}\``).join(', ');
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

  const keys = Object.keys(services).sort();
  if (keys.length === 0) {
    return { error: 'No ECS services are configured.' };
  }

  const requestedBot = typeof options.get('bot') === 'string' ? options.get('bot').trim() : '';
  if (requestedBot) {
    if (!services[requestedBot]) {
      return { error: `Unknown bot. Available bots: ${availableBots(keys)}.` };
    }
    return { action, targets: [requestedBot] };
  }

  if (keys.length === 1 || action === 'status') {
    return { action, targets: keys };
  }
  return { error: `More than one bot exists. Specify the \`bot\` option: ${availableBots(keys)}.` };
}

export function parsePowerComponent(interaction, services) {
  const data = interaction?.data ?? {};
  const keys = Object.keys(services).sort();
  if (keys.length === 0) return { error: 'No ECS services are configured.' };

  if (data.custom_id === 'power:select' && data.component_type === 3) {
    const key = Array.isArray(data.values) ? data.values[0] : '';
    if (!services[key]) return { error: `Unknown bot. Available bots: ${availableBots(keys)}.` };
    return { action: 'status', targets: [key], component: true };
  }

  const match = typeof data.custom_id === 'string' ? BUTTON_ID.exec(data.custom_id) : null;
  if (data.component_type !== 2 || !match) return { error: 'Unsupported component.' };
  const [, action, key] = match;
  if (!services[key]) return { error: `Unknown bot. Available bots: ${availableBots(keys)}.` };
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
  if (targets.length === 1 && services[targets[0]]) return [buttonRow(targets[0])];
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
