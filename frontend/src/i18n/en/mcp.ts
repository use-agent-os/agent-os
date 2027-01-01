import { defineNamespace } from '../registry'

export const mcp = defineNamespace('mcp', {
  // Validation (logic.ts).
  errorName: 'Enter a server name.',
  errorNameCharset: 'Use letters, numbers, dots, underscores, or hyphens.',
  errorNameTaken: 'This server name already exists.',
  errorCommand: 'Enter a command.',
  errorArgs: 'Close the open quote.',
  errorUrlScheme: 'Use an HTTP or HTTPS URL.',
  errorUrl: 'Enter a valid absolute URL.',
  errorHeadersObject: 'Headers must be a JSON object.',
  errorHeaderValues: 'Header values must be strings.',
  errorHeadersJson: 'Enter valid JSON.',
  errorTimeout: 'Choose a timeout from 1 to 600 seconds.',

  // Transport + detail labels (logic.ts).
  transportStreamableHttp: 'Streamable HTTP',
  transportSse: 'SSE',
  transportStdio: 'Local process',
  detailIncomplete: 'Configuration incomplete',

  // Presets (presets.ts).
  robinhoodTitle: 'Robinhood agentic trading',
  robinhoodPurpose: "Connect AgentOS to Robinhood's remote MCP server.",
  robinhoodRisk:
    'Trading tools act on a real brokerage account. Review every order the agent proposes.',

  // Per-server presentation (logic.ts).
  statePaused: 'Paused',
  statePausedDetail: 'Runtime disabled',
  stateUnavailable: 'Status unavailable',
  stateUnavailableDetail: 'Live gateway status is unavailable',
  stateConnected: 'Connected',
  stateConnectedDetail_one: '{count} registered tool',
  stateConnectedDetail_other: '{count} registered tools',
  stateAuthorization: 'Authorization required',
  stateAuthorizationDetail: 'Sign in before tools can load',
  stateOffline: 'Disconnected',
  stateOfflineDetail: 'Ready to connect',
  stateRetrying: 'Reconnecting',
  retryBoot: 'The server did not connect.',
  retryExited: 'The server stopped.',
  retryAttempts_one: '{count} failed attempt.',
  retryAttempts_other: '{count} failed attempts.',
  retryNext: 'Next attempt at {time}.',
  retryError: 'Last error: {message}',
} as const)
