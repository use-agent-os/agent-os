import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useMemo, useState } from 'react'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webSetConfig'
import { callWithSecret } from '@/lib/secret-write'
import type { SettingsSnapshot } from '@/views/settings/snapshot'
import {
  mergeModelOptions,
  offlineTierModels,
  type ModelListEntry,
  type ModelOption,
} from '@/views/setup/logic'
import { providerAdapter, type FormValues } from './onboarding-adapters'

interface ProbeResult {
  models?: ModelListEntry[]
  error?: string | null
}

function text(value: unknown): string {
  return String(value ?? '').trim()
}

function connectionParams(providerId: string, values: FormValues): Record<string, unknown> {
  const params: Record<string, unknown> = { providerId }
  if (text(values.api_key_env)) params.apiKeyEnv = text(values.api_key_env)
  if (text(values.base_url)) params.baseUrl = text(values.base_url)
  return params
}

/** The models a probe listed; it answers with an error text instead of failing. */
function probedModels(result: ProbeResult | null | undefined): ModelListEntry[] {
  if (result?.models?.length) return result.models
  throw new Error(result?.error || t('webSetConfig.modelsNone'))
}

export interface ProviderModels {
  options: ModelOption[]
  loading: boolean
  /** Why the provider's own list is missing, or ''. */
  error: string
  /** Read the list again; with form values, ask the provider using those. */
  reload(values?: FormValues): void
}

/**
 * The models of one provider. `models.list` answers for the active provider
 * and the public catalogs; any other one is asked directly
 * (`providers.probe`) with its saved connection. Never with what is being
 * typed: a half-typed base URL must not be sent the stored key. That takes a
 * press on Reload.
 */
export function useProviderModels(snapshot: SettingsSnapshot, providerId: string): ProviderModels {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  // A saved key or a provider switch changes what can be listed: read again.
  const queryKey = ['settings', 'models', providerId, snapshot.revision ?? '']
  const query = useQuery({
    queryKey,
    enabled: Boolean(providerId),
    staleTime: 60_000,
    retry: false,
    placeholderData: (prev: ModelListEntry[] | undefined, prevQuery) =>
      prevQuery?.queryKey[2] === providerId ? prev : undefined,
    queryFn: async (): Promise<ModelListEntry[]> => {
      const listed = await rpc.call<ModelListEntry[]>('models.list', { provider: providerId })
      if (Array.isArray(listed) && listed.length) return listed
      const spec = providerAdapter.specs(snapshot).find((s) => s.providerId === providerId)
      // A probe also sends a one-token turn. Looking at a subscription CLI or a
      // local server must not start one: those are asked on Reload only.
      if (spec?.requiresApiKey === false) throw new Error(t('webSetConfig.modelsAsk'))
      const saved = spec ? providerAdapter.seed(snapshot, spec) : {}
      return probedModels(
        await rpc.call<ProbeResult>('providers.probe', connectionParams(providerId, saved)),
      )
    },
  })

  const [manual, setManual] = useState({ providerId: '', busy: false, error: '' })
  const mine = manual.providerId === providerId ? manual : null

  const probeTyped = async (values: FormValues) => {
    const params = connectionParams(providerId, values)
    const apiKey = text(values.api_key)
    if (apiKey) {
      // A pasted key replaces the variable, as it does on Apply.
      delete params.apiKeyEnv
      params.apiKey = apiKey
    }
    setManual({ providerId, busy: true, error: '' })
    let error = ''
    try {
      const result = await (apiKey
        ? callWithSecret<ProbeResult>(rpc, 'providers.probe', params)
        : rpc.call<ProbeResult>('providers.probe', params))
      queryClient.setQueryData(queryKey, probedModels(result))
    } catch (e) {
      error = e instanceof Error ? e.message : String(e)
    }
    // A provider chosen meanwhile has its own state.
    setManual((m) => (m.providerId === providerId ? { providerId, busy: false, error } : m))
  }

  const profiles = snapshot.catalog?.routerProfiles?.profiles
  const options = useMemo(
    () =>
      mergeModelOptions(
        query.data,
        offlineTierModels(profiles?.find((p) => p.providerId === providerId)?.tiers),
      ),
    [query.data, profiles, providerId],
  )
  return {
    options,
    loading: query.isFetching || Boolean(mine?.busy),
    error: mine?.error || (query.isError ? query.error.message : ''),
    reload: (values) => void (values ? probeTyped(values) : query.refetch()),
  }
}
