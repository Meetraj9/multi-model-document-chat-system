import * as client from "openid-client"
import { redirect } from "next/navigation"
import type { NextRequest } from "next/server"

import { callbackUrl, getConfiguration } from "@/lib/server/oidc"
import { getSettings } from "@/lib/server/settings"
import { rememberSignIn, safeNext } from "@/lib/server/sign-in"

export async function GET(request: NextRequest) {
  const config = await getConfiguration()
  const verifier = client.randomPKCECodeVerifier()
  const state = client.randomState()
  await rememberSignIn({
    verifier,
    state,
    next: safeNext(request.nextUrl.searchParams.get("next")),
  })
  const url = client.buildAuthorizationUrl(config, {
    redirect_uri: callbackUrl(),
    scope: getSettings().AUTH_SCOPES,
    code_challenge: await client.calculatePKCECodeChallenge(verifier),
    code_challenge_method: "S256",
    state,
  })
  redirect(url.href)
}
