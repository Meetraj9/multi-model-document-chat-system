import * as client from "openid-client"
import { redirect } from "next/navigation"
import type { NextRequest } from "next/server"

import { callbackUrl, getConfiguration } from "@/lib/server/oidc"
import { createSession, sessionFromTokens } from "@/lib/server/session"
import { takeSignIn } from "@/lib/server/sign-in"

export async function GET(request: NextRequest) {
  const pending = await takeSignIn()
  if (!pending) {
    // The sign-in took too long or was started in another browser: start again.
    redirect("/session/sign-in")
  }
  // The request reaches this server at an internal address; Keycloak knows the public one.
  const current = new URL(callbackUrl())
  current.search = request.nextUrl.search
  const tokens = await client.authorizationCodeGrant(await getConfiguration(), current, {
    pkceCodeVerifier: pending.verifier,
    expectedState: pending.state,
  })
  await createSession(sessionFromTokens(tokens))
  redirect(pending.next)
}
