import "server-only"

import { cookies } from "next/headers"
import { z } from "zod"

import { getSettings } from "@/lib/server/settings"

const PendingSignIn = z.object({
  verifier: z.string(),
  state: z.string(),
  next: z.string(),
})

export type PendingSignIn = z.infer<typeof PendingSignIn>

/** A path inside this site, so a sign-in link cannot send the user elsewhere afterwards. */
export function safeNext(next: string | null): string {
  return next && next.startsWith("/") && !next.startsWith("//") && !next.startsWith("/\\")
    ? next
    : "/"
}

export async function rememberSignIn(pending: PendingSignIn): Promise<void> {
  const settings = getSettings()
  ;(await cookies()).set(settings.SIGN_IN_COOKIE, JSON.stringify(pending), {
    httpOnly: true,
    sameSite: "lax",
    secure: new URL(settings.SITE_URL).protocol === "https:",
    path: "/session/callback",
    maxAge: settings.SIGN_IN_SECONDS,
  })
}

export async function takeSignIn(): Promise<PendingSignIn | null> {
  const settings = getSettings()
  const jar = await cookies()
  const value = jar.get(settings.SIGN_IN_COOKIE)?.value
  jar.delete({ name: settings.SIGN_IN_COOKIE, path: "/session/callback" })
  if (!value) return null
  const parsed = PendingSignIn.safeParse(JSON.parse(value))
  return parsed.success ? parsed.data : null
}
