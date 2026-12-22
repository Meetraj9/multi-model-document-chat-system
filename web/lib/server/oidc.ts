import "server-only"

import * as client from "openid-client"

import { getSettings } from "@/lib/server/settings"

let configuration: Promise<client.Configuration> | undefined

// Discovery runs over the internal network. Keycloak then names its public address for the
// browser's pages and its internal one for the server's own calls.
async function discover(): Promise<client.Configuration> {
  const settings = getSettings()
  const response = await fetch(settings.AUTH_DISCOVERY_URL, { cache: "no-store" })
  if (!response.ok) {
    throw new Error(`Sign-in discovery failed with HTTP ${response.status}`)
  }
  const metadata = (await response.json()) as client.ServerMetadata
  if (metadata.issuer !== settings.AUTH_ISSUER) {
    throw new Error(`Sign-in names issuer ${metadata.issuer}, expected ${settings.AUTH_ISSUER}`)
  }
  const config = new client.Configuration(
    metadata,
    settings.AUTH_CLIENT_ID,
    undefined,
    client.ClientSecretBasic(settings.AUTH_CLIENT_SECRET),
  )
  if (new URL(settings.AUTH_DISCOVERY_URL).protocol === "http:") {
    client.allowInsecureRequests(config)
  }
  return config
}

export function getConfiguration(): Promise<client.Configuration> {
  configuration ??= discover().catch((error: unknown) => {
    configuration = undefined
    throw error
  })
  return configuration
}

export function callbackUrl(): string {
  return `${getSettings().SITE_URL}/session/callback`
}
