import "server-only"

import { z } from "zod"

const Settings = z.object({
  SITE_URL: z.url(),
  API_URL: z.url(),
  AUTH_ISSUER: z.url(),
  AUTH_DISCOVERY_URL: z.url(),
  AUTH_CLIENT_ID: z.string().default("docchat-web"),
  AUTH_CLIENT_SECRET: z.string().min(1),
  AUTH_SCOPES: z.string().default("openid profile email"),
  SESSION_REDIS_URL: z.url(),
  SESSION_COOKIE: z.string().default("docchat_session"),
  SESSION_SECONDS: z.coerce.number().int().positive().default(8 * 60 * 60),
  SIGN_IN_COOKIE: z.string().default("docchat_sign_in"),
  SIGN_IN_SECONDS: z.coerce.number().int().positive().default(10 * 60),
  // Must exceed the time the API requires a token to remain valid for a question.
  REFRESH_BEFORE_SECONDS: z.coerce.number().int().positive().default(420),
})

export type Settings = z.infer<typeof Settings>

let settings: Settings | undefined

export function getSettings(): Settings {
  settings ??= Settings.parse(process.env)
  return settings
}
