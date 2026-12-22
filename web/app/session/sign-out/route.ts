import * as client from "openid-client"

import { getConfiguration } from "@/lib/server/oidc"
import { endSession } from "@/lib/server/session"
import { getSettings } from "@/lib/server/settings"

// A form posts here, so another site cannot sign the user out with a link.
export async function POST() {
  const session = await endSession()
  if (!session) return Response.redirect(`${getSettings().SITE_URL}/`, 303)
  const url = client.buildEndSessionUrl(await getConfiguration(), {
    id_token_hint: session.idToken,
    post_logout_redirect_uri: `${getSettings().SITE_URL}/`,
  })
  return Response.redirect(url.href, 303)
}
