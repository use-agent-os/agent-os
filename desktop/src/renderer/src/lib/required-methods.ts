/**
 * The gateway RPC methods the desktop calls on top of the web console's list
 * (`frontend/src/lib/required-methods.ts`, which the desktop also uses through
 * the shared hooks and transcript).
 *
 * `tests/test_console_required_methods.py` parses this array and fails when
 * a name is not registered in the gateway's RPC registry. Add a method here
 * in the same change that starts calling it, names built at runtime included
 * (the desk's `trading.dca|trigger|bracket.<action>` writes, the LP cards'
 * `trading.lp.collect|remove`, the vault's `wallet.*`).
 *
 * Plain quoted strings only, one per entry: the test reads them with a regex.
 */
export const DESKTOP_REQUIRED_METHODS: readonly string[] = [
  'acp.close',
  'agents.files.set',
  'channels.restart',
  'config.set',
  'cron.add',
  'devices.enroll.complete',
  'devices.pair.mint',
  'devices.session.create',
  'flows.create',
  'flows.delete',
  'flows.estimate',
  'flows.get',
  'flows.import_png',
  'flows.list',
  'flows.models',
  'flows.nodes',
  'flows.restore',
  'flows.revisions',
  'flows.run',
  'flows.runs',
  'flows.save',
  'flows.stop',
  'flows.upload',
  'flows.validate',
  'memory.forget',
  'memory.recall.status',
  'onboarding.channel.disable',
  'onboarding.channel.enable',
  'onboarding.channel.remove',
  'providers.probe',
  'providers.status',
  'search.query',
  'sessions.preview',
  'trading.lp.collect',
  'trading.lp.remove',
  'trading.probe',
  'trading.sync',
  'trading.tokens.resolve',
  'trading.unwrap',
  'updates.verifyData',
  'wallet.create',
  'wallet.createBatch',
  'wallet.export',
  'wallet.exportBatch',
  'wallet.import',
  'wallet.importBatch',
  'wallet.remove',
  'wallet.removeBatch',
  'wallet.rename',
  'wallet.setPrimary',
  'wallet.setUnlockMode',
  'wallet.setup',
]
