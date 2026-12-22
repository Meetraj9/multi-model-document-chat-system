import "server-only"

import { createHash, randomBytes } from "node:crypto"
import { cookies } from "next/headers"
import * as client from "openid-client"
import { createClient } from "redis"
import { z } from "zod"

import { getConfiguration } from "@/lib/server/oidc"
import { getSettings } from "@/lib/server/settings"

const StoredSession = z.object({
  subject: z.string(),
  name: z.string(),
  roles: z.array(z.string()),
  accessToken: z.string(),
  accessExpiresAt: z.number(),
  refreshToken: z.string(),
  idToken: z.string(),
})

export type StoredSession = z.infer<typeof StoredSession>

export type SessionUser = Pick<StoredSession, "subject" | "name" | "roles">

const AccessClaims = z.object({
  sub: z.string(),
  realm_access: z.object({ roles: z.array(z.string()) }).optional(),
})

const IdentityClaims = z.object({
  sub: z.string(),
  name: z.string().optional(),
  preferred_username: z.string().optional(),
})

function newClient(url: string) {
  return createClient({ url })
}

type Redis = ReturnType<typeof newClient>

let redis: Promise<Redis> | undefined
const refreshing = new Map<string, Promise<StoredSession | null>>()

function connect(): Promise<Redis> {
  if (!redis) {
    const client = newClient(getSettings().SESSION_REDIS_URL).on("error", (error: unknown) =>
      console.error("Session store error", error)
    )
    redis = client.connect().catch((error: unknown) => {
      redis = undefined
      throw error
    })
  }
  return redis
}

function key(id: string): string {
  // Only a hash is stored, so the store's contents cannot be used as cookies.
  return `web:session:${createHash("sha256").update(id).digest("hex")}`
}

function decodePayload(token: string): unknown {
  const payload = token.split(".")[1]
  if (!payload) throw new Error("The access token is not a JWT")
  return JSON.parse(Buffer.from(payload, "base64url").toString("utf8"))
}

export function sessionFromTokens(
  tokens: client.TokenEndpointResponse & client.TokenEndpointResponseHelpers,
  previous?: StoredSession,
): StoredSession {
  const access = AccessClaims.parse(decodePayload(tokens.access_token))
  const idToken = tokens.id_token ?? previous?.idToken
  const refreshToken = tokens.refresh_token ?? previous?.refreshToken
  const expiresIn = tokens.expiresIn()
  if (!idToken || !refreshToken || expiresIn === undefined) {
    throw new Error("Sign-in returned no ID token, refresh token or expiry")
  }
  const identity = IdentityClaims.parse(decodePayload(idToken))
  return {
    subject: access.sub,
    name: identity.name ?? identity.preferred_username ?? identity.sub,
    roles: access.realm_access?.roles ?? [],
    accessToken: tokens.access_token,
    accessExpiresAt: Date.now() + expiresIn * 1000,
    refreshToken,
    idToken,
  }
}

export async function createSession(session: StoredSession): Promise<void> {
  const settings = getSettings()
  const id = randomBytes(32).toString("base64url")
  const store = await connect()
  await store.set(key(id), JSON.stringify(session), {
    expiration: { type: "EX", value: settings.SESSION_SECONDS },
  })
  const jar = await cookies()
  jar.set(settings.SESSION_COOKIE, id, {
    httpOnly: true,
    sameSite: "lax",
    secure: new URL(settings.SITE_URL).protocol === "https:",
    path: "/",
    maxAge: settings.SESSION_SECONDS,
  })
}

async function readSession(id: string): Promise<StoredSession | null> {
  const store = await connect()
  const stored = await store.get(key(id))
  return stored ? StoredSession.parse(JSON.parse(stored)) : null
}

async function sessionId(): Promise<string | undefined> {
  return (await cookies()).get(getSettings().SESSION_COOKIE)?.value
}

export async function getUser(): Promise<SessionUser | null> {
  const id = await sessionId()
  if (!id) return null
  const session = await readSession(id)
  return session && { subject: session.subject, name: session.name, roles: session.roles }
}

async function refresh(id: string, session: StoredSession): Promise<StoredSession | null> {
  const config = await getConfiguration()
  let renewed: StoredSession
  try {
    renewed = sessionFromTokens(
      await client.refreshTokenGrant(config, session.refreshToken),
      session,
    )
  } catch (error) {
    if (error instanceof client.ResponseBodyError) {
      // The sign-in ended at Keycloak, for example after a sign-out elsewhere or a timeout.
      await removeSession(id)
      return null
    }
    throw error
  }
  const store = await connect()
  await store.set(key(id), JSON.stringify(renewed), { expiration: "KEEPTTL" })
  return renewed
}

/** A valid access token for the signed-in user, renewed early so a question can finish. */
export async function getAccessToken(): Promise<string | null> {
  const id = await sessionId()
  if (!id) return null
  const session = await readSession(id)
  if (!session) return null
  const remaining = session.accessExpiresAt - Date.now()
  if (remaining > getSettings().REFRESH_BEFORE_SECONDS * 1000) {
    return session.accessToken
  }
  let pending = refreshing.get(id)
  if (!pending) {
    pending = refresh(id, session).finally(() => refreshing.delete(id))
    refreshing.set(id, pending)
  }
  return (await pending)?.accessToken ?? null
}

async function removeSession(id: string): Promise<StoredSession | null> {
  const store = await connect()
  const stored = await store.getDel(key(id))
  return stored ? StoredSession.parse(JSON.parse(stored)) : null
}

/** Ends the session here and returns it, so the sign-in can also be ended at Keycloak. */
export async function endSession(): Promise<StoredSession | null> {
  const id = await sessionId()
  const jar = await cookies()
  jar.delete(getSettings().SESSION_COOKIE)
  return id ? removeSession(id) : null
}
