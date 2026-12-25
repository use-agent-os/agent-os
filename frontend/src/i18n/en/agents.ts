import { defineNamespace } from '../registry'

export const agents = defineNamespace('agents', {
  // Create / edit dialog.
  copyName: '{name} (copy)',
  fieldIdRequired: 'Agent ID is required.',
} as const)
